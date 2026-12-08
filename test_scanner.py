
from pathlib import Path
from core.scanner import scan_folder, format_size

downloads = Path.home() / "Downloads"

print("\n========== HOMING SCANNER ==========")

report = scan_folder(str(downloads))

print(f"\nFolder: {report.folder}")
print(f"Total files: {report.total_files}")
print(f"Total storage: {format_size(report.total_size)}")

print("\n========== CATEGORY BREAKDOWN ==========")

for category, count in sorted(report.categories.items()):
    print(f"{category}: {count}")

print("\n========== FILE PREVIEW ==========")

for file in report.files[:15]:
    print(
        f"{file.name:<35} "
        f"{file.category:<12} "
        f"{format_size(file.size)}"
    )

if report.errors:
    print("\n========== ERRORS ==========")
    for error in report.errors:
        print(error)

print("\n========== SCAN COMPLETE ==========")
print("No files were moved, deleted or modified.")

from pathlib import Path
from core.scanner import scan_folder, format_size

downloads = Path.home() / "Downloads"

print("\n========== HOMING SCANNER ==========")

try:
    report = scan_folder(str(downloads))

    print(f"\nFolder: {report.folder}")
    print(f"Total files: {report.total_files}")
    print(f"Total storage: {format_size(report.total_size)}")

    print("\n========== CATEGORY BREAKDOWN ==========")

    for category, count in sorted(report.categories.items()):
        print(f"{category}: {count}")

    print("\n========== FILE PREVIEW ==========")

    for file in report.files[:15]:
        print(
            f"{file.name:<35} "
            f"{file.category:<12} "
            f"{format_size(file.size)}"
        )

    if report.errors:
        print("\n========== ERRORS ==========")
        for error in report.errors:
            print(error)

    print("\n========== SCAN COMPLETE ==========")
    print("No files were moved, deleted or modified.")

except Exception as error:
    print(f"\nScanner error: {error}")
