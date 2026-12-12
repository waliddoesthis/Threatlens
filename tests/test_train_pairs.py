import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "train"))
from build_pairs import _CMD_IN_Q, commands, jaccard  # noqa: E402


def test_commands_fills_defaults_and_joins_lines():
    test = {
        "executor": {"name": "sh", "command": "cat #{file}\n# comment\nrm #{file}"},
        "input_arguments": {"file": {"default": "/etc/shadow"}},
    }
    assert commands(test) == "cat /etc/shadow ; rm /etc/shadow"


def test_commands_drops_label_leaks_and_manual_tests():
    leak = {"executor": {"name": "command_prompt", "command": "run atomics\\T1003\\x.exe now"}}
    manual = {"executor": {"name": "manual", "steps": "click"}}
    assert commands(leak) is None
    assert commands(manual) is None


def test_benchmark_wording_is_stripped_before_the_near_copy_check():
    q = "esentutl.exe /y /vss SAM was run from cmd.exe on a server. What is this?"
    assert _CMD_IN_Q.match(q).group(1) == "esentutl.exe /y /vss SAM"
    assert jaccard({"a", "b"}, {"a", "b"}) == 1.0
    assert jaccard({"a"}, {"b"}) == 0.0
