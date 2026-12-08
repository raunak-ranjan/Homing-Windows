from pathlib import Path
import tempfile
import unittest

from core.database import initialize_database
from core.organizer import execute_organization_plan, undo_transaction
from core.planner import create_organization_plan
from core.rules_engine import (
    evaluate_rules_for_file,
    load_rules,
    preview_rules,
    remove_rule,
    save_rule,
    toggle_rule,
    validate_target_category,
)
from core.scanner import scan_folder


class RulesEngineTests(unittest.TestCase):
    def test_validate_target_category_rejects_traversal_and_invalid(self):
        self.assertEqual(validate_target_category("Documents/PDFs"), "Documents/PDFs")
        self.assertEqual(validate_target_category(r"Work\Invoices"), "Work/Invoices")

        bad_inputs = [
            "",
            "   ",
            "../Escape",
            "Documents/../Secret",
            "C:\\Windows\\System32",
            "D:/Temp",
            "/Absolute/Path",
            "Folder:Name",
            "Bad*Name",
            "CON",
            "Documents/NUL",
            "TrailingDot.",
        ]
        for bad in bad_inputs:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    validate_target_category(bad)

    def test_rule_persistence_toggle_and_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "rules.db"
            initialize_database(db_path)

            rule_id = save_rule(
                "PDF Invoices",
                "Documents/Invoices",
                priority=10,
                extension=".pdf",
                name_pattern="invoice",
                db_path=db_path,
            )
            loaded = load_rules(db_path=db_path)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].id, rule_id)
            self.assertEqual(loaded[0].target_category, "Documents/Invoices")
            self.assertTrue(loaded[0].enabled)

            toggle_rule(rule_id, False, db_path=db_path)
            self.assertEqual(load_rules(enabled_only=True, db_path=db_path), [])
            self.assertFalse(load_rules(db_path=db_path)[0].enabled)

            remove_rule(rule_id, db_path=db_path)
            self.assertEqual(load_rules(db_path=db_path), [])

    def test_priority_resolution_and_conflict_visibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "rules.db"
            initialize_database(db_path)

            save_rule(
                "Generic PDF",
                "Documents/PDFs",
                priority=50,
                extension=".pdf",
                db_path=db_path,
            )
            save_rule(
                "Invoice Priority",
                "Finance/Invoices",
                priority=10,
                extension=".pdf",
                name_pattern="invoice",
                db_path=db_path,
            )
            rules = load_rules(enabled_only=True, db_path=db_path)
            eval_result = evaluate_rules_for_file(
                rules,
                filename="invoice_2026.pdf",
                extension=".pdf",
                size_bytes=2048,
                base_category="Documents",
            )
            self.assertIsNotNone(eval_result.winning_rule)
            self.assertEqual(eval_result.winning_rule.name, "Invoice Priority")
            self.assertTrue(eval_result.has_conflict)
            self.assertIn("Generic PDF", eval_result.reason)

    def test_preview_planner_override_nested_move_and_undo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            root.mkdir()
            db_path = Path(tmp) / "homing.db"
            initialize_database(db_path)

            invoice = root / "invoice_jan.pdf"
            invoice.write_bytes(b"%PDF-1.4 invoice")
            screenshot = root / "Screenshot 2026.png"
            screenshot.write_bytes(b"\x89PNG\r\n\x1a\nshot")
            secret = root / "secret_password.pdf"
            secret.write_bytes(b"do not move")

            save_rule(
                "PDFs Folder",
                "Documents/PDFs",
                priority=20,
                extension=".pdf",
                db_path=db_path,
            )
            rules = load_rules(enabled_only=True, db_path=db_path)
            report = scan_folder(str(root))

            preview = preview_rules(report, rules=rules)
            self.assertEqual(len(preview.items), 1)
            self.assertEqual(preview.items[0].filename, "invoice_jan.pdf")
            self.assertEqual(preview.items[0].target_category, "Documents/PDFs")
            # Files were NOT moved during preview
            self.assertTrue(invoice.exists())

            # Plan with rule + user override for screenshot
            plan = create_organization_plan(
                report,
                rules=rules,
                category_overrides={str(screenshot): "Work/Captures"},
            )
            by_name = {m.filename: m for m in plan.moves}
            self.assertEqual(by_name["invoice_jan.pdf"].category, "Documents/PDFs")
            self.assertEqual(by_name["invoice_jan.pdf"].matched_rule, "PDFs Folder")
            self.assertEqual(by_name["Screenshot 2026.png"].category, "Work/Captures")
            self.assertIn("override", by_name["Screenshot 2026.png"].reason.lower())
            # Sensitive file remains skipped
            self.assertNotIn("secret_password.pdf", by_name)

            # Execute and then undo should restore everything and remove nested empty folders
            exec_res = execute_organization_plan(
                plan.moves,
                folder=str(root),
                db_path=db_path,
            )
            self.assertEqual(exec_res.successful_files, 2)
            self.assertTrue((root / "Documents" / "PDFs" / "invoice_jan.pdf").exists())
            self.assertTrue((root / "Work" / "Captures" / "Screenshot 2026.png").exists())

            undo_res = undo_transaction(exec_res.transaction_id, db_path=db_path)
            self.assertEqual(undo_res.successful_files, 2)
            self.assertTrue(invoice.exists())
            self.assertTrue(screenshot.exists())
            self.assertFalse((root / "Documents").exists())
            self.assertFalse((root / "Work").exists())


if __name__ == "__main__":
    unittest.main()
