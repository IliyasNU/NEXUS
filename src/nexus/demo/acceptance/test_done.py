import unittest

from acceptance.support import session


class Done(unittest.TestCase):
    def test_marks_only_that_task(self):
        code, output, _ = session("add One", "add Two", "done 2", "list")
        self.assertEqual((code, output[2:]), (0, ["done #2 Two", "[ ] #1 One", "[x] #2 Two"]))

    def test_unknown_id(self):
        code, output, error = session("add One", "done 7", "list")
        self.assertEqual((code, output), (1, ["added #1 One", "[ ] #1 One"]))
        self.assertIn("error:", error)
