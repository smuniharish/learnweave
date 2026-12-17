# learnweave-extend

The `learnweave-extend` skill teaches a coding agent to extend LearnWeave
through its documented extension points, and to test what it builds.

## When the agent uses it

| You need | The agent builds |
| --- | --- |
| Patterns the built-in detectors don't find | A `PatternDetector` |
| Storage in PostgreSQL, MySQL, DynamoDB, MongoDB or another database | A `Repository` |
| Authorization through an existing service | An `AccessPolicy` |
| Change notifications on Kafka, SQS, webhooks or another queue | An `EventSink` |
| An SDK or a non-chat-completions model endpoint | A `ModelProvider` |

Each one is passed to LearnWeave through `Components`. Adding LearnWeave to an
application, or configuring the bundled SQLite storage, belongs to the
[learnweave](learnweave.md) skill.

## What it contains

| Part | Purpose |
| --- | --- |
| `SKILL.md` | Which extension point fits, the rules, and the common mistakes |
| `references/` | Detectors, repositories, policies and events, model providers |
| `assets/detector_template.py` and `assets/test_detector.py` | A working detector and the tests that prove it produces evidence-backed patterns |
| `assets/repository_template.py` and `assets/test_repository_contract.py` | A storage skeleton and the promises every repository must keep |
| `scripts/check_repository.py` | Runs the storage contract against any repository factory |

## Check a storage backend

```bash
cd <skills directory>/learnweave-extend
python scripts/check_repository.py my_store:factory --path <your source directory>
```

`my_store:factory` is a zero-argument callable that returns a new repository.
The script exits 0 when every promise holds, 1 when a promise is broken and
names it, and 2 when the factory can't be loaded. Add `--json` for one JSON
object.

The rules the skill enforces:

- declare a repository durable only when committed data survives a restart,
  since production start-up rejects storage that isn't durable;
- keep commits atomic and scopes isolated;
- never add retrieval, ranking or embeddings to an extension; RetrievalLoom
  does that.
