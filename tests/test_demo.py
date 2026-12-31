"""Exercise the portable command without requiring a container engine on Mac or Windows."""

import contextlib
import io
import unittest
from unittest.mock import patch

import demo


class Walkthrough(unittest.TestCase):
    def test_sequence(self):
        auth = (demo.ROOT / "src/api/auth.rs").exists()
        row = {"id": "example", "username": "example"}
        responses = [(200, {})]
        if auth:
            responses.extend([(201, {}), (200, {"token": "sensitive"})])
        responses.extend([(201, row), (200, [row])])
        if auth:
            responses.append((204, None))

        output = io.StringIO()
        with (
            patch("demo.subprocess.run") as compose,
            patch("demo.exchange", side_effect=responses) as exchange,
            contextlib.redirect_stdout(output),
        ):
            demo.main()
        compose.assert_called_once_with(
            ["docker", "compose", "up", "--build", "-d"], cwd=demo.ROOT, check=True
        )
        self.assertEqual(exchange.call_count, len(responses))
        text = output.getvalue()
        self.assertIn("POST /users", text)
        self.assertIn("GET /users", text)
        if auth:
            self.assertIn("DELETE /sessions", text)
            self.assertNotIn("sensitive", text)
            self.assertNotIn(exchange.call_args_list[1].args[2]["password"], text)
