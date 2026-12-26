import io
import unittest

from PIL import Image

from services.leaderboard_drawer import HEADER_H, ROW_H, W, render


class LeaderboardDrawerTests(unittest.TestCase):
    def test_compact_rows_render_with_avatars_and_fallbacks(self):
        avatar = Image.new("RGBA", (64, 64), (200, 80, 40, 255))
        rows = [
            {
                "username": "A very long Rocket League player name",
                "rank_label": "D",
                "avatar": avatar,
                "mmr": 1036,
                "wins": 4,
                "losses": 0,
                "streak": 3,
            },
            {
                "username": "Player without avatar",
                "rank_label": "D",
                "avatar": None,
                "mmr": 1009,
                "wins": 1,
                "losses": 0,
                "streak": 0,
            },
        ]

        output = Image.open(io.BytesIO(render(rows)))

        self.assertEqual(output.size, (W, HEADER_H + len(rows) * ROW_H + 28))

    def test_empty_leaderboard_has_a_valid_compact_image(self):
        output = Image.open(io.BytesIO(render([])))
        self.assertEqual(output.size, (W, HEADER_H + ROW_H + 28))


if __name__ == "__main__":
    unittest.main()
