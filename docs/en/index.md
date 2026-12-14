# dokuders

🇹🇷 [Türkçe](tr/)

dokuders turns official technical documentation into a personal course. It reads the documentation of dbt, Apache Spark, PySpark, Apache Airflow, GitHub Actions, Apache Kafka, LangChain, LangGraph, Deep Agents, FastAPI, FastMCP and Jinja, shows what the docs cover and what they do not, proposes a curriculum for your approval and writes source-linked lessons. It learns how you learn and adapts the next lesson.

It is **self-hosted and single-user**: you run it on your own computer or server, protect it with an owner password (`OWNER_KEY`) and pay for model calls with your own OpenRouter key (`OPENROUTER_API_KEY`). Courses you publish can be read by anyone in the read-only showcase.

> **Note**
>
> The user interface and the generated courses are currently in Turkish. The source documentation stays in English.

## The flow

1. **Grilling**: at most 5 questions, each with a suggested answer.
2. **Scope report**: what the documentation contains and what it lacks, with evidence.
3. **Curriculum**: at most 5 modules × 4 lessons; every topic is either taught or listed as a next step.
4. **Approval**: approve, or ask for changes.
5. **Lessons**: explanation, quiz, "predict the output" code block and exercise, tied to the source.
6. **Evaluator**: rubric-based feedback on exercises, and feedback on code predictions against the expected result.
7. **Lesson chat**: answers from the course pages; hint mode while the exercise is open.
8. **Learner profile**: evidence-backed observations you can correct; the next lesson adapts.
9. **Learning path**: multi-tool goals split into single-source stages.

## Where to go next

**Usage**

- [Install locally](usage/install-local.md)
- [Install on a server (VDS)](usage/install-vds.md)
- [Secure installation](usage/secure-install.md)
- [Configuration](usage/configuration.md)
- [Create a course](usage/create-course.md)
- [Documentation sources](usage/sources.md)
- [Showcase](usage/showcase.md)

**Development**

- [Architecture](development/architecture.md)
- [Local development](development/local-dev.md)
- [Testing and CI](development/testing-ci.md)
- [Skills](development/skills.md)
- [Evals](development/evals.md)
- [Releasing](development/releasing.md)

Source code: <https://github.com/cemalcici/dokuders> (MIT license).
