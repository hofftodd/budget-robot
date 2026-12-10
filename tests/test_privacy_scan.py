import importlib.util
import string
from pathlib import Path

spec = importlib.util.spec_from_file_location("privacy_scan", Path(__file__).parent.parent / "scripts/privacy_scan.py")
ps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ps)


def hits(line, path="src/x.py", deny=()):
    return ps.scan_line(path, 1, line, list(deny))


# Every look-alike below is assembled at run time, so no literal in this public repo resembles a card number,
# routing number, SSN, key or address (other scanners, such as GitHub's, read the source too).


def luhn_valid(prefix: str, length: int) -> str:
    body = prefix + "0" * (length - len(prefix) - 1)
    return next(body + d for d in string.digits if ps.luhn_ok(body + d))


def aba_valid() -> str:
    return next(n for n in (f"{i:09d}" for i in range(10**8, 10**8 + 100)) if ps.aba_ok(n))


def test_catches_real_looking_numbers():
    assert hits("card " + luhn_valid("4", 16))
    assert hits("routing " + aba_valid())
    assert hits("ssn " + "-".join(["123", "45", "6789"]))
    assert hits("acct " + "9" + "8765" * 2 + "01")  # long number outside fixtures


def test_catches_secrets_and_emails():
    assert hits("API_KEY = " + '"' + "x" * 20 + '"')
    assert hits("someone" + "@" + "mail-provider.test")
    assert hits("GOCSPX-" + "a" * 28)


def test_lets_fakes_and_dates_through():
    assert not hits("<DTPOSTED>20261103120000", path="tests/fixtures/x.qfx")
    failing = luhn_valid("4", 16)
    failing = failing[:-1] + str((int(failing[-1]) + 1) % 10)
    assert not hits("<ACCTID>" + failing, path="tests/fixtures/x.ofx")
    assert not hits("noreply@anthropic.com and test@example.com")


def test_private_denylist():
    assert hits("Paid to Jane Q Public", deny=["jane q public"])  # privacy-scan: allow
    assert not hits("Paid to someone", deny=["jane q public"])  # privacy-scan: allow


def test_forbidden_files():
    assert any(p.search("data/secrets/token.json") for p in ps.FORBIDDEN_NAMES)
    assert any(p.search("client_secret_123.json") for p in ps.FORBIDDEN_NAMES)
    assert ps.STATEMENT_EXT.search("statements/nov.qfx")
