import unittest

from arena.variants import DEFAULT_VARIANT, ENTRIES, VARIANTS, get


class VariantTests(unittest.TestCase):
    def test_every_variant_owns_one_entry_file(self):
        self.assertEqual(len(set(ENTRIES)), len(VARIANTS))
        for key, variant in VARIANTS.items():
            with self.subTest(key=key):
                self.assertEqual(variant.entry, f"{key}.py")
                self.assertIn(variant.entry, ENTRIES)

    def test_the_default_variant_exists(self):
        self.assertIn(DEFAULT_VARIANT, VARIANTS)

    def test_unknown_variant_is_a_value_error(self):
        with self.assertRaises(ValueError) as caught:
            get("huge")
        self.assertIn("huge", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
