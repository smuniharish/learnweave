# Installation

LearnWeave supports Python 3.12, 3.13 and 3.14.

=== "uv"

    ```bash
    uv add learnweave
    ```

=== "pip"

    ```bash
    pip install learnweave
    ```

!!! note "Release status"
    LearnWeave `0.1.0` is released and available on PyPI. Install it with
    either `uv add learnweave` or `pip install learnweave`.

## What gets installed

| Package | Why |
| --- | --- |
| `pydantic` | Every request, record and configuration is a validated, immutable model. |
| `retrievalloom` | The only retrieval engine LearnWeave uses. |
| `httpx` | The model endpoint adapter. It makes no calls unless a model is configured. |

Storage uses the standard library's `sqlite3`; no database server is needed.
