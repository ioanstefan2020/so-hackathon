# Integration tests (need root)

These load BPF programs, so they run as root:

    sudo tools/test.sh --integration                     # all
    sudo tools/test.sh --integration tests/integration/test_x.py

Agents can't type the sudo password: they ask the human to run the command (`! sudo …` in Claude Code).
Mark every test class with `@needs_root` from `tests/helpers.py`, so a plain `tools/test.sh` skips it instead of failing.
