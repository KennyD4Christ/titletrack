"""The outline checker (tracker/site_plan_geometry.py). No database."""
import math

from django.test import SimpleTestCase, override_settings

from tracker.site_plan_geometry import InvalidGeometry, clean_points

SQUARE = [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5], [0.1, 0.5]]


class AcceptedTests(SimpleTestCase):
    def test_a_rectangle_a_triangle_and_a_concave_shape(self):
        self.assertEqual(clean_points(SQUARE), SQUARE)
        self.assertEqual(len(clean_points([[0.1, 0.1], [0.9, 0.1], [0.5, 0.8]])), 3)
        l_shape = [[0.1, 0.1], [0.6, 0.1], [0.6, 0.3], [0.3, 0.3], [0.3, 0.6], [0.1, 0.6]]
        self.assertEqual(clean_points(l_shape), l_shape)

    def test_either_direction_round(self):
        self.assertEqual(clean_points(SQUARE[::-1]), SQUARE[::-1])

    def test_the_edges_of_the_plan_are_inside_it(self):
        edge = [[0, 0], [1, 0], [1, 1], [0, 1]]
        self.assertEqual(clean_points(edge), [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]])

    def test_coordinates_are_rounded_to_six_decimals(self):
        result = clean_points([[0.1234564, 0.1], [0.5, 0.1], [0.5, 0.5]])
        self.assertEqual(result[0], [0.123456, 0.1])
        self.assertEqual(clean_points([[0.1234566, 0.1], [0.5, 0.1], [0.5, 0.5]])[0][0], 0.123457)

    def test_the_result_is_plain_lists_of_floats_and_does_not_change_its_input(self):
        raw = [(0.1, 0.1), (0.5, 0.1), (0.5, 0.5)]
        result = clean_points(raw)
        self.assertEqual(raw, [(0.1, 0.1), (0.5, 0.1), (0.5, 0.5)])
        self.assertTrue(all(isinstance(p, list) and all(isinstance(v, float) for v in p) for p in result))

    def test_integers_are_fine(self):
        self.assertEqual(clean_points([[0, 0], [1, 0], [1, 1]]), [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]])

    def test_it_is_deterministic(self):
        self.assertEqual(clean_points(SQUARE), clean_points(SQUARE))


class RejectedTests(SimpleTestCase):
    def assertRejected(self, points, fragment):
        with self.assertRaises(InvalidGeometry) as caught:
            clean_points(points)
        self.assertIn(fragment, str(caught.exception))

    def test_it_is_a_value_error_so_the_api_can_answer_400(self):
        self.assertTrue(issubclass(InvalidGeometry, ValueError))

    def test_not_a_list(self):
        for bad in (None, "abc", 5, {"x": 1}, {"points": SQUARE}):
            with self.subTest(bad=bad):
                self.assertRejected(bad, "list of points")

    def test_too_few_and_too_many_points(self):
        self.assertRejected([], "at least 3")
        self.assertRejected([[0.1, 0.1], [0.5, 0.5]], "at least 3")
        many = [[0.1 + 0.001 * i, 0.1 + (0.002 * i) ** 2] for i in range(65)]
        self.assertRejected(many, "at most 64")
        with override_settings(SITE_PLAN_MAX_VERTICES=4):
            self.assertEqual(len(clean_points(SQUARE)), 4)
            self.assertRejected(SQUARE + [[0.3, 0.3]], "at most 4")

    def test_exactly_the_maximum_is_fine(self):
        circle = [[0.5 + 0.4 * math.cos(2 * math.pi * i / 64), 0.5 + 0.4 * math.sin(2 * math.pi * i / 64)] for i in range(64)]
        self.assertEqual(len(clean_points(circle)), 64)

    def test_a_point_that_is_not_a_pair_of_numbers(self):
        self.assertRejected([[0.1, 0.1], [0.5], [0.5, 0.5]], "Point 2 must be a pair")
        self.assertRejected([[0.1, 0.1], [0.5, 0.1, 0.2], [0.5, 0.5]], "Point 2 must be a pair")
        self.assertRejected([[0.1, 0.1], "ab", [0.5, 0.5]], "Point 2 must be a pair")
        self.assertRejected([[0.1, 0.1], {"x": 0.5, "y": 0.1}, [0.5, 0.5]], "Point 2 must be a pair")
        self.assertRejected([[0.1, 0.1], [0.5, "0.1"], [0.5, 0.5]], "only numbers")
        self.assertRejected([[0.1, 0.1], [0.5, None], [0.5, 0.5]], "only numbers")
        self.assertRejected([[0.1, 0.1], [True, 0.1], [0.5, 0.5]], "only numbers")        # true is not 1

    def test_nan_and_infinity(self):
        for bad in (math.nan, math.inf, -math.inf):
            with self.subTest(bad=bad):
                self.assertRejected([[0.1, 0.1], [bad, 0.1], [0.5, 0.5]], "not a usable number")

    def test_outside_the_plan(self):
        for bad in (-0.000001, 1.000001, 2, -1, 10 ** 400):
            with self.subTest(bad=bad):
                self.assertRejected([[0.1, 0.1], [bad, 0.1], [0.5, 0.5]], "Point 2 is outside the plan")

    def test_the_same_point_twice_in_a_row_and_a_closed_outline(self):
        self.assertRejected([[0.1, 0.1], [0.1, 0.1], [0.5, 0.1], [0.5, 0.5]], "Points 1 and 2 are the same")
        self.assertRejected(SQUARE + [SQUARE[0]], "repeats the first")
        self.assertRejected([[0.1, 0.1], [0.5, 0.1], [0.5, 0.5], [0.10000001, 0.1]], "repeats the first")   # same after rounding

    def test_points_in_a_straight_line(self):
        self.assertRejected([[0.1, 0.1], [0.2, 0.2], [0.3, 0.3]], "straight line")
        self.assertRejected([[0.1, 0.5], [0.4, 0.5], [0.9, 0.5], [0.2, 0.5]], "straight line")

    def test_too_small(self):
        tiny = [[0.5, 0.5], [0.5005, 0.5], [0.5005, 0.5005]]                    # about 1.25e-7 of the plan
        self.assertRejected(tiny, "too small")
        with override_settings(SITE_PLAN_MIN_REGION_AREA=1e-9):
            self.assertEqual(len(clean_points(tiny)), 3)

    def test_the_smallest_allowed_area_is_allowed(self):
        # half of a 0.0014 x 0.0014 square is 9.8e-7 (too small); a 0.0015 square's half is 1.125e-6 (fine).
        self.assertRejected([[0.5, 0.5], [0.5014, 0.5], [0.5014, 0.5014]], "too small")
        self.assertEqual(len(clean_points([[0.5, 0.5], [0.5015, 0.5], [0.5015, 0.5015]])), 3)

    def test_a_bow_tie_even_when_its_two_lobes_cancel_to_zero_area(self):
        self.assertRejected([[0.1, 0.1], [0.5, 0.4], [0.5, 0.1], [0.1, 0.4]], "crosses or touches itself")
        self.assertRejected([[0.1, 0.1], [0.5, 0.5], [0.5, 0.1], [0.1, 0.5]], "crosses or touches itself")

    def test_a_corner_resting_on_another_side(self):
        self.assertRejected([[0.1, 0.1], [0.5, 0.1], [0.5, 0.5], [0.3, 0.1], [0.1, 0.5]], "crosses or touches itself")

    def test_two_corners_in_the_same_place(self):
        pinched = [[0.1, 0.1], [0.5, 0.1], [0.3, 0.3], [0.5, 0.5], [0.1, 0.5], [0.3, 0.3]]
        self.assertRejected(pinched, "crosses or touches itself")

    def test_a_side_that_doubles_back_over_itself(self):
        self.assertRejected([[0.1, 0.1], [0.5, 0.1], [0.3, 0.1], [0.3, 0.4]], "crosses or touches itself")
        self.assertRejected([[0.3, 0.4], [0.1, 0.1], [0.5, 0.1], [0.3, 0.1]], "crosses or touches itself")   # at the closing corner

    def test_two_sides_that_overlap_along_a_line(self):
        self.assertRejected([[0.1, 0.1], [0.5, 0.1], [0.5, 0.3], [0.3, 0.3], [0.3, 0.1], [0.2, 0.1], [0.2, 0.5]],
                            "crosses or touches itself")

    def test_every_rejection_has_a_message_a_person_can_act_on(self):
        for bad in ([], [[0.1, 0.1]], [[2, 2], [0, 0], [1, 0]], [[0.1, 0.1], [0.5, 0.4], [0.5, 0.1], [0.1, 0.4]]):
            with self.assertRaises(InvalidGeometry) as caught:
                clean_points(bad)
            self.assertTrue(str(caught.exception).endswith("."))
            self.assertGreater(len(str(caught.exception)), 20)
