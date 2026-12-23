import unittest

from acceptance.support import session, todo


class Add(unittest.TestCase):
    def test_single_command(self):
        self.assertEqual(todo("add", "Buy milk")[:2], (0, ["added #1 Buy milk"]))

    def test_ids_count_up(self):
        self.assertEqual(session("add One", "add Two words")[1], ["added #1 One", "added #2 Two words"])

    def test_empty_title_is_refused(self):
        code, output, error = todo("add", "  ")
        self.assertEqual((code, output), (1, []))
        self.assertIn("error:", error)
