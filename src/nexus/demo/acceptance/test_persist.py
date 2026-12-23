import os
import tempfile
import unittest

from acceptance.support import todo


class Persist(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = os.path.join(directory.name, "tasks.json")

    def run_todo(self, *arguments):
        return todo("--file", self.path, *arguments)[:2]

    def test_survives_between_runs(self):
        self.run_todo("add", "One")
        self.run_todo("add", "Zwei Äpfel")
        self.run_todo("done", "1")
        self.assertEqual(self.run_todo("list"), (0, ["[x] #1 One", "[ ] #2 Zwei Äpfel"]))

    def test_used_ids_survive_too(self):
        self.run_todo("add", "One")
        self.run_todo("delete", "1")
        self.assertEqual(self.run_todo("add", "Two"), (0, ["added #2 Two"]))

    def test_nothing_is_kept_without_a_file(self):
        todo("add", "One")
        self.assertEqual(todo("list")[1], ["no tasks"])
