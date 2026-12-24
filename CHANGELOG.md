# Changelog

## 1.2.0
- New logo and icon, and the version number in the browser tab and page heading
- The program file is now `shelf_auditor.py` (was `abs_metadata_cleaner.py`)
- Author initials are written "J. K. Rowling", whichever way the source spells them
- Fixed: a number that belongs to the title was taken for a series number, so "Fahrenheit 451: A Novel" became
  "A Novel", book 51 of "Fahrenheit 4"
- Fixed: a change of capitals alone in an author's name was not shown in the comparison
- Fixed: the names on the result tabs were white on white
- `Start Shelf Auditor.bat` for Windows, a Portainer stack, and automatic tests

## 1.1.0
- Authors and series are sent by name only, so Audiobookshelf matches or creates them reliably
- Online lookups are remembered until restart and spaced out
- Series numbers tidied ("03" becomes 3)
- Podcast libraries are skipped
- Optional dashboard password
- Stop button, filter box, subtitle switch and CSV report
