# First brief from the human

The target is `quantities`, a small library whose `parse_length` turns a written length into metres. It knows only
metres, kilometres and centimetres, written as a number, a space and a unit.

What I want by the end of the month:
- `parse_length` reads the lengths people actually write: imperial units, unit words ("kilometres", "feet"),
  thousands separators, no space before the unit, upper case, and compound lengths ("5 ft 6 in").
- The public benchmark (`work/bench/cases/`) at 95% or better, without getting worse on the held-out cases.
- Every public function documented with an example that runs (`doc_coverage` at 100).

Set goals for both metrics, open experiments for the parser, and keep each change small. Nothing new may be installed.
