# Sample Codebase

This directory contains a small but representative codebase used to
demonstrate the git_history_maker tool. It includes:

- Configuration files (``pyproject.toml``)
- A README (this file)
- A small Python package under ``src/``
- A simple test suite under ``tests/``

You can point the tool at this directory to generate a believable,
backdated Git commit history that gradually assembles the project from
an empty repository into its current state.

## Example

```bash
python -m git_history_maker \
    --source examples/sample_codebase \
    --target recreated_repo \
    --commits 30 \
    --start-days-ago 60
```
