import unittest

from acceptance.support import session, todo


class List(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(todo("list")[:2], (0, ["no tasks"]))

    def test_order_of_creation(self):
        code, output, _ = session("add Zebra", "add Apple", "list")
        self.assertEqual((code, output[2:]), (0, ["[ ] #1 Zebra", "[ ] #2 Apple"]))
