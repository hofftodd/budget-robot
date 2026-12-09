import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("privacy_scan", Path(__file__).parent.parent / "scripts/privacy_scan.py")
ps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ps)


def hits(line, path="src/x.py", deny=()):
    return ps.scan_line(path, 1, line, list(deny))


def test_catches_real_looking_numbers():
    assert hits("card 4111 1111 1111 1111")  # passes Luhn  privacy-scan: allow
    assert hits("routing 021000021")  # passes the ABA check  privacy-scan: allow
    assert hits("ssn 123-45-6789")  # privacy-scan: allow
    assert hits("acct 98765432101")  # long number outside fixtures  privacy-scan: allow


def test_catches_secrets_and_emails():
    assert hits('API_KEY = "abcdefghijklmnop1234"')  # privacy-scan: allow  gitleaks:allow
    assert hits("someone@gmail.com")  # privacy-scan: allow
    assert hits("GOCSPX-" + "a" * 28)


def test_lets_fakes_and_dates_through():
    assert not hits("<DTPOSTED>20261103120000", path="tests/fixtures/x.qfx")
    assert not hits("<ACCTID>4111111111119876", path="tests/fixtures/x.ofx")  # fails Luhn; privacy-scan: allow
    assert not hits("noreply@anthropic.com and test@example.com")


def test_private_denylist():
    assert hits("Paid to Jane Q Public", deny=["jane q public"])  # privacy-scan: allow
    assert not hits("Paid to someone", deny=["jane q public"])  # privacy-scan: allow


def test_forbidden_files():
    assert any(p.search("data/secrets/token.json") for p in ps.FORBIDDEN_NAMES)
    assert any(p.search("client_secret_123.json") for p in ps.FORBIDDEN_NAMES)
    assert ps.STATEMENT_EXT.search("statements/nov.qfx")
