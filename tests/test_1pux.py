import contextlib
import csv
import io
import json
import os
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import onepass_to_apple  # noqa: E402


def item(title, category, details):
    """Build a minimal active 1PUX item."""
    return {"uuid": title, "state": "active", "categoryUuid": category,
            "overview": {"title": title}, "details": details}


def section(*fields):
    """Build a 1PUX section from (title, value) pairs."""
    return {"title": "", "name": "",
            "fields": [{"title": t, "id": t, "value": {"string": v}}
                       for t, v in fields]}


class OnePuxTest(unittest.TestCase):

    def setUp(self):
        """Create a scratch folder and remember the process umask."""
        self.umask = os.umask(0o022)
        self.addCleanup(os.umask, self.umask)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.out = self.tmp / "out"

    def convert(self, items):
        """Export the items as a .1pux and convert it through main()."""
        data = {"accounts": [{"attrs": {"accountName": "A"}, "vaults": [
            {"attrs": {"name": "V"}, "items": items}]}]}
        pux = self.tmp / "export.1pux"
        with zipfile.ZipFile(str(pux), "w") as zf:
            zf.writestr("export.data", json.dumps(data))
        self.run_main(str(pux), "-o", str(self.out))

    def run_main(self, *args):
        """Run the command line entry point with its output silenced."""
        with mock.patch.object(sys, "argv", ["onepass_to_apple.py"] +
                               list(args)):
            with contextlib.redirect_stdout(io.StringIO()):
                onepass_to_apple.main()

    def rows(self, name):
        """Return the rows of an output CSV keyed by title."""
        with open(str(self.out / name), newline="", encoding="utf-8") as f:
            return {row["Title"]: row for row in csv.DictReader(f)}

    def test_password_item_is_imported_with_its_password(self):
        """A standalone Password item reaches the import file."""
        self.convert([item("Door", "005", {"password": "open-sesame"})])
        row = self.rows("apple_passwords_import.csv")["Door"]
        self.assertEqual("open-sesame", row["Password"])
        self.assertEqual({}, self.rows("software_licenses.csv"))

    def test_software_license_is_separated(self):
        """A Software License item goes to the licence file only."""
        self.convert([item("App", "100", {})])
        self.assertIn("App", self.rows("software_licenses.csv"))
        self.assertEqual({}, self.rows("apple_passwords_import.csv"))

    def test_card_like_fields_do_not_move_a_known_category(self):
        """Passports and logins with card-like fields are still imported."""
        fields = section(("type", "P"), ("number", "1"), ("expiry date", "2"))
        self.convert([item("Passport", "106", {"sections": [fields]}),
                      item("Bank", "001", {"sections": [fields]})])
        self.assertEqual({"Passport", "Bank"},
                         set(self.rows("apple_passwords_import.csv")))

    def test_license_like_fields_do_not_move_a_known_category(self):
        """A login with licence-like fields is still imported."""
        fields = section(("version", "1"), ("license key", "K"))
        self.convert([item("Shop", "001", {"sections": [fields]})])
        self.assertIn("Shop", self.rows("apple_passwords_import.csv"))

    def test_card_kept_in_a_secure_note_is_separated(self):
        """A secure note that holds a card goes to the card file."""
        fields = section(("type", "visa"), ("number", "1"),
                         ("expiry date", "2"))
        self.convert([item("Card note", "003", {"sections": [fields]})])
        self.assertIn("Card note", self.rows("credit_cards.csv"))

    def test_output_is_readable_by_the_owner_only(self):
        """No output file or folder grants group or other access."""
        self.convert([item("Door", "005", {"password": "x"})])
        for path in [self.out] + list(self.out.rglob("*")):
            mode = stat.S_IMODE(os.stat(str(path)).st_mode)
            self.assertEqual(0, mode & 0o077, path)

    def test_temp_folder_is_removed_when_the_export_is_invalid(self):
        """The unzipped copy is removed when the script exits early."""
        pux = self.tmp / "bad.1pux"
        with zipfile.ZipFile(str(pux), "w") as zf:
            zf.writestr("secret.txt", "s")
        scratch = self.tmp / "scratch"
        scratch.mkdir()
        with mock.patch.object(tempfile, "tempdir", str(scratch)):
            with self.assertRaises(SystemExit):
                self.run_main(str(pux), "-o", str(self.out))
        self.assertEqual([], list(scratch.iterdir()))

    def test_secure_delete_removes_the_output(self):
        """Secure delete removes the files and the folder."""
        self.convert([item("Door", "005", {"password": "x"})])
        with mock.patch("builtins.input", return_value="YES"):
            with self.assertRaises(SystemExit):
                self.run_main("export.1pux", "-o", str(self.out),
                              "--secure-delete")
        self.assertFalse(self.out.exists())

    def test_secure_delete_survives_a_file_it_cannot_overwrite(self):
        """A file that fails to overwrite is still deleted."""
        self.out.mkdir()
        (self.out / "a.csv").write_text("secret")
        with mock.patch.object(os, "fsync", side_effect=OSError("nope")):
            with contextlib.redirect_stdout(io.StringIO()):
                onepass_to_apple.secure_delete_dir(self.out)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
