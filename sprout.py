from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from jinja2 import Environment
from jinja2.ext import Extension

from sprout import (
    CurrentYearExtension,
    GitDefaultsExtension,
    LicenseExtension,
    ManifestContext,
    ProjectPostActionOptions,
    Question,
    author_questions,
    description_question,
    git_questions,
    github_context,
    license_question,
    render_project,
    repository_url_question,
    should_skip_license_file,
    skip_workflows,
    snake_case,
    validate_repository_name,
    workflow_question,
)

# Helpers

python_version_choices = [
    ("3.10", "Python 3.10"),
    ("3.11", "Python 3.11"),
    ("3.12", "Python 3.12"),
    ("3.13", "Python 3.13"),
    ("3.14", "Python 3.14"),
]

github_actions_choices = [
    ("tests", "Run tests"),
    ("lint", "Lint and format"),
    ("publish", "Publish to PyPI"),
]

project_type_choices = [
    ("library", "Library"),
    ("cli", "Command-line tool (CLI)"),
]

workflow_paths = {
    ".github/workflows/test.yml.jinja": "tests",
    ".github/workflows/lint.yml.jinja": "lint",
    ".github/workflows/publish.yml.jinja": "publish",
}


def py_versions_range(min_version: str, max_version: str) -> list[str]:
    min_major, min_minor = map(int, min_version.split("."))
    _, max_minor = map(int, max_version.split("."))
    return [f"{min_major}.{minor}" for minor in range(min_minor, max_minor + 1)]


def py_classifiers(min_version: str, max_version: str) -> list[str]:
    return [
        f"Programming Language :: Python :: {version}"
        for version in py_versions_range(min_version, max_version)
    ]


def black_target_versions(min_version: str, max_version: str) -> list[str]:
    return [
        f"py{version.replace('.', '')}"
        for version in py_versions_range(min_version, max_version)
    ]


def toml_string(value: object) -> str:
    return json.dumps(str(value), ensure_ascii=False)


class PythonVersionExtension(Extension):
    def __init__(self, environment: Environment) -> None:
        super().__init__(environment)
        environment.globals["py_versions_range"] = py_versions_range
        environment.globals["py_classifiers"] = py_classifiers
        environment.globals["black_target_versions"] = black_target_versions
        environment.globals["toml_string"] = toml_string


def parse_python_version(value: object) -> tuple[int, int]:
    major, minor = str(value).split(".")
    return int(major), int(minor)


def validate_package_name(
    value: str, answers: Mapping[str, object]
) -> tuple[bool, str | None]:
    del answers
    name = value.strip()
    if not name:
        return False, "Package name is required."
    if not re.fullmatch(r"[a-z][_a-z0-9]*", name):
        return (
            False,
            "Package name must be snake_case and start with a letter (letters, numbers, underscores).",
        )
    return True, None


def validate_max_version(
    value: str, answers: Mapping[str, object]
) -> tuple[bool, str | None]:
    if "python_min_version" not in answers:
        return True, None
    if parse_python_version(answers["python_min_version"]) > parse_python_version(
        value
    ):
        return (
            False,
            "Minimum Python version must be less than or equal to the maximum version.",
        )
    return True, None


def validate_default_version(
    value: str, answers: Mapping[str, object]
) -> tuple[bool, str | None]:
    if "python_min_version" not in answers or "python_max_version" not in answers:
        return True, None
    min_version = parse_python_version(answers["python_min_version"])
    max_version = parse_python_version(answers["python_max_version"])
    default_version = parse_python_version(value)
    if not (min_version <= default_version <= max_version):
        return False, "Default Python version must be within the supported range."
    return True, None


def filtered_version_choices(
    *,
    min_version: str | None = None,
    max_version: str | None = None,
) -> list[tuple[str, str]]:
    min_tuple = parse_python_version(min_version) if min_version else None
    max_tuple = parse_python_version(max_version) if max_version else None
    choices: list[tuple[str, str]] = []
    for value, label in python_version_choices:
        current = parse_python_version(value)
        if min_tuple and current < min_tuple:
            continue
        if max_tuple and current > max_tuple:
            continue
        choices.append((value, label))
    return choices


def normalize_answers(answers: Mapping[str, object]) -> dict[str, object]:
    normalized = dict(answers)
    normalized.update(github_context(str(normalized.get("repository_url") or "")))
    return normalized


# Sprout manifest

template_dir = "template"

extensions: Sequence[type[Extension]] = (
    GitDefaultsExtension,
    PythonVersionExtension,
    CurrentYearExtension,
    LicenseExtension,
)


def title(context: ManifestContext) -> str:
    return f"Generating a Python project in {context.destination}"


def should_skip_file(relative_path: str, answers: Mapping[str, object]) -> bool:
    raw_actions = answers.get("github_actions", [])
    github_actions = raw_actions if isinstance(raw_actions, Sequence) else []

    if relative_path == ".python-versions.jinja" and not (
        answers.get("project_type") == "library" or "publish" in github_actions
    ):
        return True
    if should_skip_license_file(relative_path, answers):
        return True
    if skip_workflows(relative_path, answers, workflow_paths):
        return True
    if relative_path == ".readthedocs.yaml.jinja" and not answers.get(
        "setup_readthedocs"
    ):
        return True
    if relative_path.startswith("docs/") and not answers.get("setup_readthedocs"):
        return True
    if relative_path.endswith("/cli.py.jinja") and answers.get("project_type") != "cli":
        return True
    return False


def questions(env: Environment, destination: Path) -> list[Question]:
    suggested_package = snake_case(
        destination.name, fallback="my_package", digit_prefix="pkg"
    )

    def default_repo_name(answers: Mapping[str, object]) -> str:
        package = answers.get("package_name") or suggested_package
        return str(package).replace("_", "-") or "my-package"

    def python_max_version_choices(
        answers: Mapping[str, object],
    ) -> list[tuple[str, str]]:
        raw = answers.get("python_min_version")
        return filtered_version_choices(min_version=str(raw) if raw else None)

    def default_python_max_version(answers: Mapping[str, object]) -> str:
        available = [value for value, _ in python_max_version_choices(answers)]
        if "3.14" in available:
            return "3.14"
        return available[-1] if available else "3.14"

    def python_default_version_choices(
        answers: Mapping[str, object],
    ) -> list[tuple[str, str]]:
        raw_min = answers.get("python_min_version")
        raw_max = answers.get("python_max_version")
        return filtered_version_choices(
            min_version=str(raw_min) if raw_min else None,
            max_version=str(raw_max) if raw_max else None,
        )

    def default_python_default_version(answers: Mapping[str, object]) -> str:
        available = [value for value, _ in python_default_version_choices(answers)]
        if "3.12" in available:
            return "3.12"
        for key in (
            answers.get("python_max_version"),
            answers.get("python_min_version"),
        ):
            if key in available:
                return str(key)
        return available[-1] if available else "3.12"

    return [
        Question(
            key="package_name",
            prompt="Python package name",
            help="Use a valid Python identifier (snake_case).",
            default=suggested_package,
            validators=[validate_package_name],
        ),
        Question(
            key="repo_name",
            prompt="Repository name",
            help="Typically the package name with dashes.",
            default=default_repo_name,
            validators=[validate_repository_name],
        ),
        *author_questions(env, allow_empty=True),
        description_question(),
        Question(
            key="project_type",
            prompt="Project type",
            choices=project_type_choices,
            default="library",
        ),
        repository_url_question(
            env,
            repo_name_key="repo_name",
            fallback_repo_name="my-package",
            default_repo_name=default_repo_name,
        ),
        *git_questions(),
        Question(
            key="python_min_version",
            prompt="Minimum supported Python version",
            choices=python_version_choices,
            default="3.10",
        ),
        Question(
            key="python_max_version",
            prompt="Maximum supported Python version",
            choices=python_max_version_choices,
            default=default_python_max_version,
            validators=[validate_max_version],
        ),
        Question(
            key="python_default_version",
            prompt="Default development Python version",
            choices=python_default_version_choices,
            default=default_python_default_version,
            validators=[validate_default_version],
        ),
        license_question(),
        workflow_question(github_actions_choices, default=[]),
        Question.yes_no(
            key="setup_readthedocs",
            prompt="Set up Read the Docs documentation?",
            help_text="Adds the Sphinx/Furo docs setup and Read the Docs config.",
            default=True,
        ),
        Question.yes_no(
            key="readme_badges",
            prompt="Include README badges?",
            help_text="Adds test, lint, and publish workflow status badges to the README.",
            default=True,
        ),
    ]


def apply(context: ManifestContext) -> list[Path]:
    return render_project(
        context,
        answers=normalize_answers(context.answers),
        skip=should_skip_file,
        post_actions=ProjectPostActionOptions(fallback_repo_name="my-package"),
    )
