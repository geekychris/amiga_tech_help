"""Guard against credential literals that secret scanners (GitGuardian) flag."""
import pathlib
import re
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
THIS = pathlib.Path(__file__).name

# NAME=<quoted literal> for password/secret-ish names, and "password"-style
# literals passed to create_user / setenv.
PATTERNS = [
    re.compile(r"""(?i)\b\w*(?:PASSWORD|SECRET)\w*\s*=\s*(['"])[^'"$<{\s]{6,}\1"""),
    re.compile(r"""setenv\(\s*['"]\w*(?:PASSWORD|SECRET)\w*['"]\s*,\s*['"][^'"]{4,}['"]"""),
    # "username": ..., "password": ... key pair in one expression (login forms).
    re.compile(r"""(?i)['"]user(?:name)?['"]\s*:[^\n]*['"](?:\w*_)?password['"]\s*:"""),
    # a literal passed as a new/current/old password value.
    re.compile(r"""(?i)['"](?:new_|current_|old_)?password['"]\s*:\s*['"][^'"]{4,}['"]"""),
    # a literal handed to verify_password / set_password.
    re.compile(r"""(?:verify_password|set_password)\(\s*(?:[\w\[\]"']+\s*,\s*)?['"][^'"]{4,}['"]"""),
    re.compile(r"""create_user\(\s*['"][^'"]+['"]\s*,\s*['"][^'"]{4,}['"]"""),
]


# Outside a git checkout (a release zip, or the Docker image, which has no
# .git) the source tree is walked instead, skipping environments, data and
# vendored or generated directories that git would not track.
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache",
             "raw", "processed", "logs", "vendor"}


def _files():
    try:
        return subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True,
                                       stderr=subprocess.DEVNULL).split()
    except (OSError, subprocess.CalledProcessError):
        out = []
        for p in ROOT.rglob("*"):
            rel = p.relative_to(ROOT)
            if p.is_file() and not SKIP_DIRS.intersection(rel.parts[:-1]):
                out.append(str(rel))
        return out


def _scan():
    files = _files()
    hits = []
    for f in files:
        p = ROOT / f
        if p.name == THIS or p.suffix not in {".md", ".py", ".sh", ".yaml", ".yml"}:
            continue
        for n, line in enumerate(p.read_text(errors="ignore").splitlines(), 1):
            if any(r.search(line) for r in PATTERNS):
                hits.append(f"{f}:{n}: {line.strip()}")
    return hits


class PatternSelfTest(unittest.TestCase):
    """The new patterns match samples assembled at run time (so this file
    itself stays clean)."""

    def _hit(self, line):
        return any(r.search(line) for r in PATTERNS)

    def test_pair_and_literal_samples_are_caught(self):
        q = '"'
        bad = [
            "data={" + q + "user" + "name" + q + ": 'a', " + q + "pass" + "word" + q + ": pw}",
            "json={" + q + "new_pass" + "word" + q + ": " + q + "abcdef" + q + "}",
            "auth.verify_" + "password(" + q + "abcdef" + q + ", h)",
            "auth.set_" + "password(u[1], " + q + "abcdef" + q + ")",
        ]
        for line in bad:
            self.assertTrue(self._hit(line), line)

    def test_helper_usage_is_clean(self):
        self.assertFalse(self._hit("_creds.login(client, 'alice', OLD_PW)"))
        self.assertFalse(self._hit("auth.set_password(u['id'], NEW_PW)"))


class NoHardcodedSecrets(unittest.TestCase):
    def test_no_hardcoded_credential_literals(self):
        hits = _scan()
        self.assertFalse(hits, "hardcoded credential literals:\n" + "\n".join(hits))
