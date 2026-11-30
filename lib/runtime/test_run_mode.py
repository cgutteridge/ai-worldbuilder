"""Unattended execution requires the explicit, shared environment variable."""
import os
import unittest
from unittest import mock

from run_mode import is_unattended


class UnattendedTest(unittest.TestCase):
    def test_explicit_truthy_values_only(self):
        for value in ('1', 'true', 'YES', ' on ', '', '0', 'false', 'no', 'overnight'):
            with self.subTest(value=value), mock.patch.dict(os.environ, {'UNATTENDED': value}):
                self.assertEqual(is_unattended(), value.strip().lower() in {'1', 'true', 'yes', 'on'})

    def test_unset_is_attended_even_with_other_automation_flags(self):
        with mock.patch.dict(os.environ, {'CI': 'true', 'OVERNIGHT': '1'}, clear=True):
            self.assertFalse(is_unattended())
