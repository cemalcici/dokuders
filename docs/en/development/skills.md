# Skills

🇹🇷 [Türkçe](https://dokuders.cemalcici.com/latest/tr/development/skills/)

Agent procedures are not embedded in prompts. Each agent's know-how lives in its own `SKILL.md` file next to the agent code, so you can change how an agent behaves without touching Python.

## Where they are

```sh
find src/dokuders/agents -name SKILL.md
```

| Skill | Agent | Purpose |
| --- | --- | --- |
| `course/skills/grilling` | Course agent | Interview steps, question limit, `CourseBrief` rules |
| `course/subagent_skills/kapsam-raporu` | Source explorer | Scope report: what is and is not in the docs |
| `course/subagent_skills/mufredat` | Curriculum designer | Modules, lessons, glossary, deferred topics |
| `lesson/skills/anlatim` | Lesson writer | Explanation blocks |
| `lesson/skills/quiz` | Lesson writer | Quiz blocks |
| `lesson/skills/kod-blogu` | Lesson writer | "Predict the output" code blocks |
| `lesson/skills/alistirma` | Lesson writer | Exercise and rubric |
| `lesson/skills/uyarlama` | Lesson writer | Adapting to the learner profile |
| `evaluator/degerlendirme` | Evaluator | Marking rubric lines and code predictions |
| `chat/ders-sohbeti` | Lesson chat | Answering from course pages |
| `chat/ipucu` | Lesson chat | Hint mode while the exercise is open |
| `reflector/yansitma` | Reflector | Writing evidence-backed observations |
| `path/skills/rota` | Path agent | Learning path stages and skipping |

Skills are written in Turkish because the courses are.

## How they are loaded

- Deep agents (course, lesson, path) get the skills directory through a read-only filesystem backend (`skills=["/skills/"]`). The model sees each skill's `name` and `description` and reads the full file when it needs it.
- The design subagents, evaluator, chat and reflector load their `SKILL.md` body as the system prompt. The chat's hint skill is added by middleware only in hint mode.

Every `SKILL.md` starts with YAML frontmatter:

```markdown
---
name: grilling
description: When to use this skill, in one or two sentences.
---
# Grilling
...
```

Tests check that the frontmatter is present and that `name` matches the directory for lesson skills. Agents cannot write to these files: the backend is read-only.

## Example: change the question limit

The grilling skill starts with:

```markdown
**Soru sınırı: 5**
```

("Question limit: 5".) Change it to `3`, rebuild (`docker compose up -d --build web`, or restart `reflex run`) and create a new course: the agent now asks at most three questions and moves on to the brief sooner. Nothing in Python changed; the flow changed because the procedure changed.

Know where the skill ends and code begins:

- `ask_learner` has a hard safety cap of 8 questions and, inside a learning-path stage, a cap of 2. A skill limit above 8 has no effect.
- Evidence rules (TOC entries, headings, searched chunks), scope accounting, the 5 × 4 curriculum size and the three-proposal limit are enforced in code. A skill can make an agent stricter, but cannot loosen these.

## Changing a skill safely

1. Edit the `SKILL.md`; keep the frontmatter.
2. Rebuild or restart, then run the flow end to end with a real goal.
3. For grilling changes, run the grilling eval and compare with `evals/results/grilling_summary.md` (see [Evals](evals.md)).
4. Read a few transcripts, not just the scores: the first grilling eval passed every deterministic check while transcripts still showed semantic errors.
5. In the pull request, describe the behavior change and how you checked it.
