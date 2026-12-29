import unittest

from laserbox.tools.motion_tuning_optimizer import MotionCandidate, MotionObservation, TuningLimits, candidate_grid, optimize, score_observation


class MotionTuningOptimizerTests(unittest.TestCase):
    def test_empty_data_returns_no_recommendation(self):
        result = optimize([])
        self.assertFalse(result["recommendation_allowed"])

    def test_grid_is_bounded_and_deterministic(self):
        baseline = MotionCandidate(1000, 500, 1000, 1, 0, 0)
        first = candidate_grid(baseline)
        second = candidate_grid(baseline)
        self.assertEqual(first, second)
        self.assertEqual(len(first), 24)
        self.assertLessEqual(max(item.max_speed for item in first), 1100)

    def test_missed_steps_are_rejected(self):
        candidate = MotionCandidate(1000, 500, 1000)
        observation = MotionObservation(candidate, 900, 0.01, 0.1, 10, missed_steps=True)
        self.assertEqual(score_observation(observation, TuningLimits()), float("-inf"))

    def test_recommendation_requires_repeated_baseline_and_candidate_data(self):
        baseline = MotionCandidate(1000, 500, 1000)
        faster = MotionCandidate(1100, 550, 1100)
        observations = []
        for candidate, speed in ((baseline, 900), (faster, 1000)):
            for trial in range(3):
                observations.append(MotionObservation(candidate, speed, 0.01, 0.1, 10, repeat=1,
                    trial_id=f"{speed}-{trial}", path_id="fixed", elapsed_ms=1200 if speed == 900 else 1100))
        result = optimize(observations, baseline=baseline)
        self.assertTrue(result["recommendation_allowed"])

    def test_rejected_data_is_json_and_repeats_do_not_create_observations(self):
        from laserbox.tools.motion_tuning_optimizer import canonical_report
        c = MotionCandidate(100, 100, 100)
        result = optimize([MotionObservation(c, 80, 0.11, 0.1, 1, repeat=3)], baseline=c)
        self.assertFalse(result["recommendation_allowed"])
        self.assertIsNone(result["ranked"][0]["mean_score"])
        self.assertNotIn("Infinity", canonical_report(result))
        self.assertFalse(result["comparable_trials"])
        self.assertEqual(len(candidate_grid(c, s_curves=(0.0, 0.5))), 48)

    def test_duplicate_ids_and_unmatched_paths_are_rejected(self):
        from dataclasses import replace
        c = MotionCandidate(100, 100, 100)
        runs = [MotionObservation(candidate, 80, .01, .1, 10, trial_id=str(i), path_id="a",
                    elapsed_ms=100-i) for i, candidate in enumerate([c]*3 + [replace(c, jerk=99)]*3)]
        self.assertTrue(optimize(runs, baseline=c)["recommendation_allowed"])
        for change in (dict(path_id="b"), dict(trial_id="0"), dict(elapsed_ms=None),
                       dict(tracking_error_mm=.012), dict(vibration_rms=1.1), dict(thermal_delta_c=22)):
            modified = runs[:-1] + [replace(runs[-1], **change)]
            self.assertFalse(optimize(modified, baseline=c)["recommendation_allowed"])

    def test_pid_values_are_preserved_as_candidates(self):
        candidate = MotionCandidate(1000, 500, 1000, kp=2, ki=0.1, kd=0.02)
        self.assertEqual(candidate.kp, 2)
        self.assertEqual(candidate.ki, 0.1)
        self.assertEqual(candidate.kd, 0.02)


if __name__ == "__main__":
    unittest.main()
