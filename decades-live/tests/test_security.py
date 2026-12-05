"""Surface guards: only TMDB hosts, no Nuvio API, no key on the CLI."""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

RUNTIME_FILES = sorted(
    list((BASE / "decades_live").glob("*.py"))
    + [BASE / "refresh.py", BASE / "validate_covers.py", BASE / "vendor" / "decades_selection.py"]
)
ALLOWED_HOSTS = {"api.themoviedb.org", "image.tmdb.org"}


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class SecuritySurfaceTests(unittest.TestCase):
    def test_only_tmdb_hosts_are_referenced(self):
        hosts: set[str] = set()
        for path in RUNTIME_FILES:
            hosts.update(re.findall(r"https?://([^/\s\"']+)", _text(path)))
        self.assertTrue(hosts)
        self.assertEqual(hosts - ALLOWED_HOSTS, set())

    def test_no_nuvio_or_third_party_profile_api(self):
        for path in RUNTIME_FILES + [BASE / "publish_covers.sh"]:
            text = _text(path).lower()
            for forbidden in ("nuvio.app", "supabase", "izlemeli", "firebase", "trakt.tv"):
                self.assertNotIn(forbidden, text, f"{path.name} references {forbidden}")

    def test_no_shell_escape_or_credential_write_in_python(self):
        for path in RUNTIME_FILES:
            text = _text(path)
            for forbidden in ("os.system(", "subprocess.", "shell=True", "write_text(secret", "write_bytes(secret"):
                self.assertNotIn(forbidden, text, f"{path.name} contains {forbidden}")

    def test_api_key_is_never_a_cli_argument(self):
        text = "\n".join(_text(path) for path in [BASE / "refresh.py", BASE / "validate_covers.py"])
        for forbidden in ('"--api-key"', '"--api_key"', '"--apikey"', '"--tmdb-key"', 'add_argument("--key"'):
            self.assertNotIn(forbidden, text)

    def test_package_contains_no_environment_or_credential_files(self):
        for path in BASE.rglob("*"):
            if not path.is_file():
                continue
            name = path.name.lower()
            self.assertNotIn(name, {".env", ".env.local", "credentials.json", "secrets.json"}, str(path))
            self.assertNotEqual(path.suffix.lower(), ".pem", str(path))


if __name__ == "__main__":
    unittest.main()
