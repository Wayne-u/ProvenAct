import unittest

from src.inventory import total_cost


class InventoryTests(unittest.TestCase):
    def test_total_cost_includes_quantity(self):
        lines = [
            {"price": 4.5, "quantity": 3},
            {"price": 8.0, "quantity": 1},
        ]

        self.assertEqual(total_cost(lines), 21.5)


if __name__ == "__main__":
    unittest.main()
