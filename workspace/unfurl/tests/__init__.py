"""The unfurl test suite.

Many tests make calls fail on purpose (a tool that raises, an engine error). Outside the tests, a session in which
something went wrong keeps its folder for review (DESIGN.md decision 41). Here that would leave one folder per such
test behind, so it is off by default; the tests of decision 41 turn it on for their own stores.
"""

from unfurl import session

session.KEEP_ON_ERROR = False
