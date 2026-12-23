import unittest

from acceptance.support import session


class Delete(unittest.TestCase):
    def test_removes_only_that_task(self):
        code, output, _ = session("add One", "add Two", "delete 1", "list")
        self.assertEqual((code, output[2:]), (0, ["deleted #1 One", "[ ] #2 Two"]))

    def test_ids_are_not_used_again(self):
        _, output, _ = session("add One", "add Two", "delete 2", "add Three", "list")
        self.assertEqual(output[3:], ["added #3 Three", "[ ] #1 One", "[ ] #3 Three"])

    def test_unknown_id(self):
        code, _, error = session("delete 1")
        self.assertEqual(code, 1)
        self.assertIn("error:", error)
