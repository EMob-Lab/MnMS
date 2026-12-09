# Contributing to MnMS

Thanks for your interest in contributing to MnMS!
Here are a few guidelines explaining how new features, bug fixes, etc.
may be proposed by contributors.


## Development environment

The first step is to set up a development environment on your local machine.
See [DEVELOPMENT.md](DEVELOPMENT.md) for how to proceed,
and how to run the common development tasks (building, testing, packaging).

Among these tasks, the following quality checks are worth running regularly while you work,
as they catch problems early, when they are still quick to fix:
- [install the pre-commit hook](DEVELOPMENT.md#set-up-pre-commit-hook) once,
  so that file formatting is checked on each commit;
- [run the linter](DEVELOPMENT.md#run-the-linter) (`ruff check`) to spot common coding mistakes;
- [run the test suite](DEVELOPMENT.md#run-the-test-suite) (`pytest`),
  both to check that the features you are developing work as expected,
  and to make sure that your changes do not break existing features (regressions).

Integration with most IDEs is available for these tools, especially for the linter
[Ruff](https://docs.astral.sh/ruff/editors/setup/).


## Coding conventions

- Code and comments must be written in English.
- Indent with space characters, not tabs. The indentation width is 4 space characters.
- Long lines must be avoided, for readability: lines should not exceed 120 characters.
- Use [snake_case](https://en.wikipedia.org/wiki/Snake_case) for variables, functions and methods,
  and [UpperCamelCase](https://en.wikipedia.org/wiki/Camel_case) for classes and types.
- Names starting with a single underscore are internal:
  use this prefix for anything not meant to be used from outside its module or class
  (cf. [PEP8 recommendation](https://peps.python.org/pep-0008/#method-names-and-instance-variables)).
  Conversely, do not use such names from elsewhere: do not import them from another module,
  and do not access them on an object other than `self`.


## Forks and Git branch naming

External contributors should
[fork](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/working-with-forks/fork-a-repo)
the reference repository https://github.com/EMob-Lab/MnMS, to work on their own Git branches.

Alternatively, people with write access to the reference repository may directly
create and store their Git branches there. In that case, please use the following naming
convention for Git branches:
- `fix/<developer-name>/<fix-short-description>` for bug fixes (e.g. `fix/jsmith/pt-waiting-time`),
- `feature/<developer-name>/<feature-short-description>` for new features (or any other change).

This way, the owner of each branch is easy to identify, which helps keep stale branches
out of the reference repository.


## Submitting a pull request

Changes are proposed for integration into the `main` branch of the reference repository through a
[pull request](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/proposing-changes-to-your-work-with-pull-requests/creating-a-pull-request)
(see also
[creating a pull request from a fork](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/proposing-changes-to-your-work-with-pull-requests/creating-a-pull-request-from-a-fork)).
Before being merged, each pull request goes through two steps:
- the quality checks described in [development environment](#development-environment)
  are run automatically, and any issue they report must be fixed;
- the repository maintainers review the changes, and may ask questions or request modifications.

To make the review easier and faster:
- Write a description for the repository maintainers, explaining what the change does and why.
- **Prefer short pull requests**: one pull request is one feature or one bug fix.
  Do not mix several unrelated features in a single pull request.
