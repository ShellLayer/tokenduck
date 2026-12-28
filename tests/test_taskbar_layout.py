"""Synthetic button bounds only. Never query Explorer or the desktop."""

import random
import unittest

from taskbar_layout import TaskbarLayout


class TaskbarLayoutTests(unittest.TestCase):
    def setUp(self):
        self.layout = TaskbarLayout()

    def place(self, occupied, sample=None, *, tray=1502, width=240, minimum=162, offset=1, host=1):
        return self.layout.place(0, tray, occupied, width, minimum, offset, host=host, sample=sample)

    def test_no_scanner_preserves_existing_tray_alignment(self):
        self.assertEqual(self.place(None), (1261, 240))
        self.assertEqual(self.place(None, tray=1600), (1359, 240))
        self.assertEqual(self.place(None, tray=1600, offset=-10), (1360, 240))
        self.assertEqual(self.place([], offset=8000), (0, 240))
        self.assertEqual(self.place([], tray=201, offset=8000), (0, 201))

    def test_right_side_readable_gap_preferred_over_full_width_left_gap(self):
        self.assertEqual(self.place([(0, 68), (600, 1340)]), (1340, 162))
        self.assertEqual(self.place([(0, 68), (600, 1341)]), (360, 240))

    def test_largest_remaining_gap_and_no_free_space(self):
        self.assertEqual(self.place([(0, 170), (300, 1410)]), (170, 130))
        self.assertEqual(self.place([(0, 170), (171, 1502)]), (170, 1))
        self.assertIsNone(self.place([(-5, 900), (890, 1610)]))
        self.assertIsNone(self.place([], tray=0))
        self.assertIsNone(self.place([]))
        self.assertEqual(self.place([]), (1261, 240))

    def test_alternating_full_and_single_free_scans_do_not_flash(self):
        for sample in range(0, 20, 2):
            self.assertIsNone(self.place([(0, 1502)], sample))
            self.assertIsNone(self.place([], sample+1))
            self.assertIsNone(self.place([], sample+1))
        self.assertEqual(self.place([], 20), (1261, 240))

    def test_overlapping_unsorted_spans_and_trailing_controls(self):
        buttons = [(1350, 1380), (560, 1080), (1070, 1080), (100, 332),
                   (1380, 1900), (1190, 1190), (1210, 1190), (-50, 100), (600, 1023)]
        self.assertEqual(self.place(buttons), (1110, 240))
        self.assertEqual(self.place(reversed(buttons), offset=200), (1080, 240))

    def test_immediate_avoidance_and_recovery_only_after_two_distinct_samples(self):
        self.assertEqual(self.place([], 10), (1261, 240))
        self.assertEqual(self.place([(300, 1322)], 11), (1322, 180))
        for _ in range(20):
            self.assertEqual(self.place([], 12), (1322, 180))
        self.assertEqual(self.place([(300, 1322)], 13), (1322, 180))
        self.assertEqual(self.place([], 14), (1322, 180))
        self.assertEqual(self.place([], 15), (1261, 240))

    def test_manual_change_is_immediate_while_scanner_is_between_reads(self):
        self.assertEqual(self.place([(600, 1322)], 1), (1322, 180))
        self.assertEqual(self.place(None, width=165), (1336, 165))
        self.assertEqual(self.place(None, width=165, offset=10), (1327, 165))
        self.assertEqual(self.place(None, tray=1470, width=165, offset=10), (435, 165))

    def test_missing_measurement_does_not_overwrite_last_known_buttons(self):
        self.assertEqual(self.place([(850, 1400)], 1), (610, 240))
        for n in range(2, 8):
            self.assertEqual(self.place(None, n), (610, 240))
        self.assertEqual(self.place([], 8), (610, 240))
        self.assertEqual(self.place(None, 9), (610, 240))
        self.assertEqual(self.place([], 10), (1261, 240))

    def test_new_host_or_dpi_drops_old_measurements_including_pending_moves(self):
        self.assertEqual(self.place([(600, 1400)], 1, host=(501, 96)), (360, 240))
        self.assertEqual(self.place([], 2, host=(501, 96)), (360, 240))
        self.assertEqual(self.place(None, 2, host=(501, 144)), (1261, 240))
        self.assertEqual(self.place([(600, 1400)], 2, host=(902, 144)), (360, 240))
        self.assertEqual(self.layout.place(-2560, -320, [(-2500, -1250)], 480, 324, 16,
                                           host=(903, 192), sample=2), (-816, 480))

    def test_random_transitions_never_hit_buttons_or_notification_area(self):
        rng = random.Random(20261229)
        for sample in range(1000):
            left = rng.choice((-500, 0, 137))
            right = left + rng.randint(1, 92)
            occupied = [(left + rng.randint(-10, 99), left + rng.randint(-10, 99))
                        for _ in range(rng.randint(0, 8))]
            preferred = rng.randint(6, 50)
            minimum = rng.randint(3, preferred)
            offset = rng.randint(-2, 100)
            result = self.layout.place(left, right, occupied, preferred, minimum, offset, sample=sample)
            # A pixel-by-pixel check makes no assumptions about interval merging.
            free = {p for p in range(left, right) if not any(a <= p < b for a, b in occupied)}
            if not free:
                self.assertIsNone(result)
                continue
            x, width = result
            self.assertTrue(1 <= width <= preferred)
            self.assertTrue(set(range(x, x + width)) <= free)
            self.assertEqual(self.layout.place(left, right, occupied, preferred, minimum, offset,
                                               sample=sample), result)


if __name__ == "__main__":
    unittest.main()
