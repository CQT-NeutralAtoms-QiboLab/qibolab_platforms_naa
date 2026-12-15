# Reviewed December snapshot

QM fixtures are unmodified files from `qm-customer-success/customer-cqt-wilkowski`
commit `a4aa152666a66e791e8ed4b2b08f8f0e2470f0ce` (`cqt-dev`). Lab fixtures are
from `cqt-naa/cqt-naa` commit `f50126ecba3c92f7046e78f11f164b7f63c6861f`
(`cqt-dev`). Preserve these files as historical test inputs, not runnable examples.

The reference harness copies the reviewed files into a temporary installation,
using the original sibling references for unchanged sources. It substitutes a
synthetic classifier bundle path and mocked instrument/training interfaces. It
executes the current sequence file and experiment class definitions, plus the
unchanged lab submission code; it does not execute QUA bodies, compile on OPX,
access a camera or train an actual classifier. The real `shared.py` is checked
against its accepted digest while its instrument-dependent functions are mocked.

The lab YAML has two images per shot, so two requested shots mean four captured
frames in these tests. The device database is retained for provenance; offline
tests cannot establish whether protocol revision 9 matches installed hardware.
