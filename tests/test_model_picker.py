import unittest
from desktop import ranked_models

class ModelPickerTest(unittest.TestCase):
    def test_recommended_rank_and_legacy_exclusion(self):
        keys = ["v426cuda", "rife-v4.23", "rife-v4.25-heavy", "dain", "v426trt", "rife-v4.24", "rifevs", "rife-v4.26-large", "rife-v4.25-lite", "rife-v4.25", "v426"]
        rows = [dict(id=k,label=k,backend="test",available=k not in ("v426cuda","v426trt")) for k in keys]
        result = ranked_models(rows)
        self.assertEqual([v["id"] for v in result.values()], ["v426","rife-v4.26-large","rifevs","rife-v4.25","rife-v4.25-heavy","rife-v4.25-lite"])
        self.assertIn("recommended", list(result)[0])
        self.assertTrue(all("NCNN /" in name for name in result))
        self.assertFalse(any("NVIDIA" in x for x in result))
        self.assertEqual(len(rows), 11)
    def test_setup_last_even_if_high_rank(self):
        rows = [dict(id="v426",label="RIFE",backend="Vulkan",available=False),dict(id="rifevs",label="RIFE",backend="Vulkan",available=True)]
        self.assertEqual([v["id"] for v in ranked_models(rows).values()], ["rifevs","v426"])

if __name__=="__main__": unittest.main()
