
from pathlib import Path

from core.scanner import scan_folder
from core.planner import create_organization_plan


downloads = Path.home() / "Downloads"

print("\n========== HOMING ORGANIZATION PLANNER ==========")

report = scan_folder(str(downloads))

plan = create_organization_plan(report)

print(f"\nFiles scanned: {report.total_files}")
print(f"Files ready to organise: {plan.total_files}")
print(f"Files skipped: {len(plan.skipped)}")

print("\n========== PROPOSED FOLDERS ==========")

for category, count in sorted(plan.category_counts.items()):
    print(f"{category}: {count} files")

print("\n========== MOVE PREVIEW ==========")

for move in plan.moves[:20]:

    print(f"\nFile: {move.filename}")
    print(f"Category: {move.category}")
    print(f"From: {move.source}")
    print(f"To: {move.destination}")
    print(f"Status: {move.status}")

print("\n========== SAFETY CHECK ==========")

print("Plan generated successfully.")
print("No files were moved.")
print("No folders were created.")
print("No files were deleted or modified.")
print("\n========== PROTECTED / SKIPPED FILES ==========")

for item in plan.skipped:
    print(item)
print("\n========== PLANNING COMPLETE ==========")
