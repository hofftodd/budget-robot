"""The Drive folder: New/ (drop statements here), Processed/YYYY/, Failed/ and Summaries/."""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from typing import Any, Protocol

FOLDER_MIME = "application/vnd.google-apps.folder"
SHEET_MIME = "application/vnd.google-apps.spreadsheet"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SUBFOLDERS = ("New", "Processed", "Failed", "Summaries")


@dataclass
class DriveFile:
    id: str
    name: str
    mime_type: str = ""
    md5: str = ""
    created: str = ""
    link: str = ""


@dataclass
class Folders:
    root: str
    new: str
    processed: str
    failed: str
    summaries: str


class Drive(Protocol):
    def ensure_folders(self, root_name: str, root_id: str = "") -> Folders: ...
    def list_files(self, folder_id: str) -> list[DriveFile]: ...
    def download(self, f: DriveFile) -> bytes: ...
    def move(self, f: DriveFile, from_id: str, to_id: str, note: str | None = None) -> None: ...
    def subfolder(self, parent_id: str, name: str) -> str: ...
    def create_sheet(self, name: str, parent_id: str) -> str: ...


def _q(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


class GoogleDrive:
    def __init__(self, service: Any) -> None:
        self.api = service.files()
        self._folders: dict[tuple[str, str], str] = {}

    def subfolder(self, parent_id: str, name: str) -> str:
        key = (parent_id, name)
        if key in self._folders:
            return self._folders[key]
        folder_id: str
        q = f"name = '{_q(name)}' and '{_q(parent_id)}' in parents and mimeType = '{FOLDER_MIME}' and trashed = false"
        found = self.api.list(q=q, fields="files(id)", pageSize=1, spaces="drive").execute().get("files", [])
        if found:
            folder_id = str(found[0]["id"])
        else:
            folder_id = self.api.create(
                body={"name": name, "mimeType": FOLDER_MIME, "parents": [parent_id]}, fields="id"
            ).execute()["id"]
            folder_id = str(folder_id)
        self._folders[key] = folder_id
        return folder_id

    def ensure_folders(self, root_name: str, root_id: str = "") -> Folders:
        root = root_id or self.subfolder("root", root_name)
        ids = {name: self.subfolder(root, name) for name in SUBFOLDERS}
        return Folders(root, ids["New"], ids["Processed"], ids["Failed"], ids["Summaries"])

    def list_files(self, folder_id: str) -> list[DriveFile]:
        q = f"'{_q(folder_id)}' in parents and trashed = false and mimeType != '{FOLDER_MIME}'"
        out: list[DriveFile] = []
        token = None
        while True:
            resp = self.api.list(
                q=q,
                pageSize=100,
                pageToken=token,
                orderBy="createdTime",
                fields="nextPageToken, files(id, name, mimeType, md5Checksum, createdTime, webViewLink)",
            ).execute()
            for f in resp.get("files", []):
                out.append(
                    DriveFile(
                        f["id"],
                        f["name"],
                        f.get("mimeType", ""),
                        f.get("md5Checksum", ""),
                        f.get("createdTime", ""),
                        f.get("webViewLink", ""),
                    )
                )
            token = resp.get("nextPageToken")
            if not token:
                return out

    def download(self, f: DriveFile) -> bytes:
        from googleapiclient.http import MediaIoBaseDownload

        if f.mime_type == SHEET_MIME:
            request = self.api.export_media(fileId=f.id, mimeType=XLSX_MIME)
        else:
            request = self.api.get_media(fileId=f.id)
        buf = io.BytesIO()
        downloader = MediaIoBaseDownload(buf, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        return buf.getvalue()

    def move(self, f: DriveFile, from_id: str, to_id: str, note: str | None = None) -> None:
        body = {"description": note} if note is not None else {}
        self.api.update(fileId=f.id, addParents=to_id, removeParents=from_id, body=body, fields="id").execute()

    def create_sheet(self, name: str, parent_id: str) -> str:
        created = self.api.create(
            body={"name": name, "mimeType": SHEET_MIME, "parents": [parent_id]}, fields="id"
        ).execute()
        return str(created["id"])


@dataclass
class MemoryDrive:
    """A Drive stand-in for tests: folders by id, each holding files with their bytes."""

    folders: dict[str, dict[str, tuple[DriveFile, bytes]]] = field(default_factory=dict)
    names: dict[tuple[str, str], str] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)

    def subfolder(self, parent_id: str, name: str) -> str:
        key = (parent_id, name)
        if key not in self.names:
            self.names[key] = f"{parent_id}/{name}"
            self.folders[self.names[key]] = {}
        return self.names[key]

    def ensure_folders(self, root_name: str, root_id: str = "") -> Folders:
        root = root_id or self.subfolder("root", root_name)
        ids = {name: self.subfolder(root, name) for name in SUBFOLDERS}
        return Folders(root, ids["New"], ids["Processed"], ids["Failed"], ids["Summaries"])

    def put(self, folder_id: str, name: str, data: bytes, md5: str = "") -> DriveFile:
        import hashlib

        f = DriveFile(
            id=f"file{sum(len(v) for v in self.folders.values()) + 1}-{name}",
            name=name,
            md5=md5 or hashlib.md5(data).hexdigest(),
        )
        self.folders.setdefault(folder_id, {})[f.id] = (f, data)
        return f

    def list_files(self, folder_id: str) -> list[DriveFile]:
        return [f for f, _ in self.folders.get(folder_id, {}).values()]

    def download(self, f: DriveFile) -> bytes:
        for files in self.folders.values():
            if f.id in files:
                return files[f.id][1]
        raise FileNotFoundError(f.id)

    def move(self, f: DriveFile, from_id: str, to_id: str, note: str | None = None) -> None:
        entry = self.folders[from_id].pop(f.id)
        self.folders.setdefault(to_id, {})[f.id] = entry
        if note is not None:
            self.notes[f.id] = note

    def create_sheet(self, name: str, parent_id: str) -> str:
        return f"sheet-{name}"
