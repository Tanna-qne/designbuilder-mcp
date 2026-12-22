"""Regression checks for paired CAD probe scoring, no CUDA or model files needed."""
import unittest

from sympoint_compare import compare, furniture_check, paired, pooled


def score(index, weight=1):
    scores = [0.] * 35
    scores[index] = weight
    return scores


class SymPointCompareTests(unittest.TestCase):
    def test_each_primitive_has_equal_weight(self):
        self.assertEqual(pooled([score(31, 80), score(32, 1), score(32, .2)]), 32)
        self.assertEqual(pooled([score(33, .01)]), 33)

    def test_reject_bad_scores(self):
        for scores in ([], [[1]*34], [[0]*35], [score(0, -1)],
                       [score(1, float('inf'))], [score(3, float('nan'))]):
            with self.subTest(scores=scores), self.assertRaises(ValueError):
                pooled(scores)

    def test_furniture_veto(self):
        self.assertFalse(furniture_check(True, 13))
        self.assertFalse(furniture_check(True, 30))
        self.assertTrue(furniture_check(True, 31))
        self.assertFalse(furniture_check(False, 32))

    def test_source_weighting_and_agreement(self):
        rows = [
            dict(source='a', kind='wall', weak_label=1, method='parallel', x=True, y=False),
            dict(source='a', kind='dimension', weak_label=0, method='edge', x=False, y=True),
            dict(source='a', kind='furniture', weak_label=0, method='parallel', x=True, y=False),
            dict(source='b', kind='furniture', weak_label=0, method='edge', x=True, y=False),
        ]
        result = compare(rows, 'x')
        self.assertEqual(result['total'], 2)
        self.assertEqual(result['parallel'], 1)
        self.assertAlmostEqual(result['macro'], 1/3)
        self.assertAlmostEqual(result['balanced'], 2/3)
        self.assertEqual(paired(rows, 'x', 'y'), [1, 0, 1])
        self.assertEqual(paired(rows, 'x', 'x'), [0, 2, 0])


if __name__ == '__main__':
    unittest.main()