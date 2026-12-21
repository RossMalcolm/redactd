"""The guard checks its 8-bit model with made-up secrets when it loads (redactd.guard.load)."""
import unittest

from redactd.guard.load import canaries, reliable


class Canaries(unittest.TestCase):
    def test_new_made_up_secrets_each_time_with_no_known_format(self):
        from redactd.guard.baselines import formats
        a, b = canaries(), canaries()
        self.assertNotEqual(a, b)
        for text, value in a:
            self.assertIn(value, text)
            self.assertEqual(formats(text), [])        # only the model can find these

    def test_a_backend_that_marks_the_secrets_is_reliable(self):
        finds = lambda text: [(text.find(v), text.find(v) + len(v)) for _, v in CURRENT if v in text]
        global CURRENT
        CURRENT = canaries()
        import redactd.guard.load as load
        original = load.canaries
        load.canaries = lambda: CURRENT
        try:
            self.assertTrue(reliable(finds))
            self.assertFalse(reliable(lambda text: []))                                   # misses everything
            self.assertFalse(reliable(lambda text: [(s[0], s[1] - 3) for s in finds(text)]))  # leaves the end showing
        finally:
            load.canaries = original


CURRENT = []

if __name__ == "__main__":
    unittest.main()
