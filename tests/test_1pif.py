import contextlib
import csv
import io
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import onepass_to_apple  # noqa: E402

SAMPLE = Path(__file__).resolve().parent / "fixtures" / "sample.1pif"


class OnePifTest(unittest.TestCase):

    def setUp(self):
        """Convert the synthetic sample export into a scratch folder."""
        self.umask = os.umask(0o022)
        self.addCleanup(os.umask, self.umask)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.out = self.tmp / "out"
        self.convert(SAMPLE)
        self.imported = self.rows("apple_passwords_import.csv")

    def convert(self, source, *options):
        """Run the command line entry point and return what it printed."""
        printed = io.StringIO()
        argv = ["onepass_to_apple.py", str(source), "-o", str(self.out)]
        with mock.patch.object(sys, "argv", argv + list(options)):
            with contextlib.redirect_stdout(printed):
                onepass_to_apple.main()
        return printed.getvalue()

    def rows(self, name):
        """Return the rows of an output CSV keyed by title."""
        with open(str(self.out / name), newline="", encoding="utf-8") as f:
            return {row["Title"]: row for row in csv.DictReader(f)}

    def test_items_land_in_the_right_file(self):
        """Every active item is written to exactly one destination."""
        self.assertEqual(
            {"Full login", "Bare secret", "Garage door", "Build server",
             "Old account", "Old passport", "Me", "Wifi note",
             "Unknown type", "Same URL", ""}, set(self.imported))
        self.assertEqual({"Visa"}, set(self.rows("credit_cards.csv")))
        self.assertEqual({"Editor licence"},
                         set(self.rows("software_licenses.csv")))

    def test_login_uses_the_designated_credentials(self):
        """Designated fields win over fields merely named username."""
        row = self.imported["Full login"]
        self.assertEqual("alex@example.com", row["Username"])
        self.assertEqual('p,a"ss-1', row["Password"])

    def test_login_notes_hold_every_other_field(self):
        """Custom fields, form fields and extra URLs are kept in Notes."""
        self.assertEqual("\n".join([
            "First line",
            "Second line\u2028third",
            "--- 1Password Custom Fields ---",
            "member number: M-42",
            "recovery code: rec-123",
            "joined: 1955-11-12",
            "renews: 2020-12",
            "ship to: 1 Example St, Sampletown, 12345, nz",
            "plan: gold",
            "one-time password: otpauth://totp/Shop:alex"
            "?secret=JBSWY3DPEHPK3PXP&issuer=Shop",
            "username: decoy user",
            "password: decoy pass",
            "--- Additional URLs ---",
            "https://shop.example.com/",
            "https://help.example.com/",
        ]), self.imported["Full login"]["Notes"])
        self.assertEqual("https://www.example.com/",
                         self.imported["Full login"]["URL"])

    def test_otpauth_uri_is_unchanged(self):
        """An otpauth URI is passed through as exported."""
        self.assertEqual(
            "otpauth://totp/Shop:alex?secret=JBSWY3DPEHPK3PXP&issuer=Shop",
            self.imported["Full login"]["OTPAuth"])

    def test_bare_otp_secret_becomes_a_uri(self):
        """A plain base32 secret is wrapped in an otpauth URI."""
        self.assertEqual(
            "otpauth://totp/Bare%20secret?secret=JBSWY3DPEHPK3PXP",
            self.imported["Bare secret"]["OTPAuth"])

    def test_unusable_otp_value_stays_in_the_notes(self):
        """A code that is not base32 goes to Notes instead of OTPAuth."""
        row = self.imported["Same URL"]
        self.assertEqual("", row["OTPAuth"])
        self.assertIn("app code: steam://ABC", row["Notes"])

    def test_repeated_url_is_listed_once(self):
        """The primary URL is not repeated as an additional URL."""
        row = self.imported["Same URL"]
        self.assertEqual("https://same.example.com/", row["URL"])
        self.assertNotIn("Additional URLs", row["Notes"])

    def test_credentials_outside_form_fields_are_found(self):
        """Password, server and legacy account credentials are imported."""
        found = {title: (self.imported[title]["Username"],
                         self.imported[title]["Password"])
                 for title in ("Garage door", "Build server", "Old account")}
        self.assertEqual({"Garage door": ("", "5336"),
                          "Build server": ("root", "srv-pass"),
                          "Old account": ("old-user", "old-pass")}, found)
        self.assertEqual("legacy", self.imported["Old account"]["Notes"])

    def test_items_without_sections_keep_their_fields(self):
        """Values an old item stores outside sections reach Notes."""
        self.assertEqual("\n".join([
            "--- 1Password Custom Fields ---", "type: P", "number: X123",
            "issuing authority: Example Office", "expiry date: 2020-03-09",
        ]), self.imported["Old passport"]["Notes"])

    def test_values_repeated_by_sections_are_listed_once(self):
        """Address, phone and date parts are not repeated in Notes."""
        self.assertEqual("", self.imported["Me"]["Username"])
        self.assertEqual("\n".join([
            "--- 1Password Custom Fields ---",
            "address: Sampletown, 12345, nz", "home: 555-1",
            "birth date: 1990-01-02", "username: nickname",
        ]), self.imported["Me"]["Notes"])

    def test_unknown_type_is_imported(self):
        """An unrecognised record type keeps its values."""
        self.assertIn("some value: kept",
                      self.imported["Unknown type"]["Notes"])

    def test_folder_name_and_tags_are_kept(self):
        """The folder title is added to the item's tags."""
        self.assertEqual("shop, Shopping", self.rows(
            "all_fields_flat.csv")["Full login"]["tags"])

    def test_trashed_item_is_counted_but_not_converted(self):
        """A trashed item only appears in the state breakdown."""
        self.assertNotIn("Binned", self.rows("all_fields_flat.csv"))
        self.assertIn("trashed: 1", (self.out / "report.txt").read_text(
            encoding="utf-8"))

    def test_attachments_are_copied_for_the_owner_only(self):
        """Attachments keep their item folder and are private."""
        copied = self.out / "files" / "LOGIN1" / "codes.txt"
        self.assertEqual("attachment body\n", copied.read_text())
        for path in [self.out] + list(self.out.rglob("*")):
            mode = stat.S_IMODE(os.stat(str(path)).st_mode)
            self.assertEqual(0, mode & 0o077, path)

    def test_data_file_can_be_given_directly(self):
        """The data file inside the export works like the folder."""
        shutil.rmtree(str(self.out))
        self.convert(SAMPLE / "data.1pif")
        self.assertEqual(set(self.imported),
                         set(self.rows("apple_passwords_import.csv")))
        self.assertTrue((self.out / "files" / "LOGIN1").is_dir())

    def test_dry_run_writes_only_the_report(self):
        """A dry run leaves no secrets behind."""
        shutil.rmtree(str(self.out))
        printed = self.convert(SAMPLE, "--dry-run")
        self.assertEqual(["report.txt"],
                         [p.name for p in self.out.iterdir()])
        for text in (printed, (self.out / "report.txt").read_text(
                encoding="utf-8")):
            self.assertNotIn("5336", text)

    def test_unreadable_records_are_reported(self):
        """Broken and foreign records are listed and the rest converted."""
        source = self.tmp / "broken.1pif"
        good = (SAMPLE / "data.1pif").read_text(encoding="utf-8")
        source.write_text('\ufeff' + good +
                          '{"broken": \n{"category": "001"}\n',
                          encoding="utf-8")
        last = good.count("\n") + 2
        self.convert(source)
        report = (self.out / "report.txt").read_text(encoding="utf-8")
        self.assertIn("NOT CONVERTED: 2 record(s)\n"
                      "  line {}: not valid JSON\n"
                      "  line {}: no typeName".format(last - 1, last), report)
        self.assertIn("Full login", self.rows("apple_passwords_import.csv"))

    def test_export_without_usable_records_is_an_error(self):
        """An export with nothing readable stops with an error."""
        source = self.tmp / "foreign.1pif"
        source.write_text('{"category": "001"}\n')
        with self.assertRaises(SystemExit) as stopped:
            self.convert(source)
        self.assertEqual(1, stopped.exception.code)


if __name__ == "__main__":
    unittest.main()
