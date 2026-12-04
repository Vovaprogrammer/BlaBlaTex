"""Загрузка Markdown-шаблонов инструкций агента."""

from jinja2 import Environment, PackageLoader, StrictUndefined

from app.modules.projects.tools import TemplateGuide

_ENV = Environment(
    loader=PackageLoader("app.modules.agent", "prompts"),
    undefined=StrictUndefined,
    autoescape=False,
    auto_reload=False,
    trim_blocks=True,
)


def render_instructions(guide: TemplateGuide | None = None) -> str:
    """Системная роль и инструкции по подготовке отчёта."""
    system = _ENV.get_template("system.md").render()
    report = _ENV.get_template("report.md").render(guide=guide)
    return f"{system}\n\n{report}"


def render_section_request(section_json: str) -> str:
    """Запрос для одного раздела подтверждённого плана."""
    return _ENV.get_template("section.md").render(section_json=section_json)


def render_section_repair(diagnostic_json: str) -> str:
    """Запрос на исправление ошибок обязательной сборки."""
    return _ENV.get_template("section_repair.md").render(diagnostic_json=diagnostic_json)


def render_vision_instructions() -> str:
    """Инструкции для описания скриншота без домыслов."""
    return _ENV.get_template("vision.md").render()


def render_plan_instructions() -> str:
    """Инструкции для составления плана без редактирования файлов."""
    return _ENV.get_template("plan.md").render()
