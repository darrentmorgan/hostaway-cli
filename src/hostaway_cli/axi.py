"""How ``hsctl`` speaks to whoever reads its stdout: TOON documents, hints and errors.

The CLI is an AXI - an agent experience interface (docs/adr/0005). Everything a
command has to say goes to stdout as TOON, the compact notation an agent reads
for fewer tokens than JSON: data, refusals and the next commands worth running.
The surface banner and anything else diagnostic stays on stderr (docs/adr/0004).

Three kinds of text leave through here and nowhere else:

* a **document** - the TOON a command answers with, which a write emits in two
  parts: what it is about to do before anything is sent, and what happened after;
* a **hint block** - ``help[N]:`` and ``notices[N]:``, one line each, the form
  the AXI guidelines use for next steps and warnings;
* an **error** - ``error:``, ``code:`` and a hint block, closing the document.

This module also owns the click classes behind the command tree, because a usage
mistake is an error like any other: an unknown flag or a missing argument is
answered on stdout, listing what the command does accept, rather than in a box on
stderr that an agent never reads.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from typing import Any, NoReturn, get_args, get_origin

import typer
from toon_format import encode
from typer._click import Context, HelpFormatter, Parameter
from typer._click.exceptions import BadParameter, ClickException, NoSuchOption, UsageError
from typer.core import TyperArgument, TyperCommand, TyperGroup, TyperOption
from typer.exceptions import Abort

__all__ = [
    "USAGE_CODE",
    "AxiCommand",
    "AxiGroup",
    "Refusal",
    "cell",
    "document",
    "emit",
    "fail",
    "hint_block",
]

# The ``code:`` a usage mistake carries. Every other code is the caller's to name.
USAGE_CODE = "usage"

# Primitive cell values a TOON table can hold as they are. Anything else - a list
# of calendar values, a photo's four captions - would turn a table into an
# indented list, so it is written as compact JSON in one cell instead.
PRIMITIVES = (str, int, float, bool, type(None))


def cell(value: Any) -> Any:
    """A value as one table cell: itself when primitive, compact JSON otherwise.

    Nothing is shortened. A diff is what an applied write is approved from, and a
    cell cut short is a change nobody saw.
    """
    if isinstance(value, PRIMITIVES):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def hint_block(name: str, lines: Sequence[str]) -> str:
    """``name[N]:`` and one indented line per hint, or nothing when there are none."""
    if not lines:
        return ""
    # A hint is read one line at a time, so a newline inside one (an amenity name,
    # a path) would start a line that belongs to nothing.
    return f"{name}[{len(lines)}]:\n" + "\n".join(
        "  " + " ".join(line.splitlines()) for line in lines
    )


def document(
    data: Mapping[str, Any],
    *,
    notices: Sequence[str] = (),
    hints: Sequence[str] = (),
) -> str:
    """One stdout document: the TOON body, then any notices, then any next steps."""
    parts = [
        encode(dict(data)) if data else "",
        hint_block("notices", notices),
        hint_block("help", hints),
    ]
    return "\n".join(part for part in parts if part)


def emit(
    data: Mapping[str, Any],
    *,
    notices: Sequence[str] = (),
    hints: Sequence[str] = (),
) -> None:
    """Write one document to stdout now.

    A write calls this twice: once with the diff before anything is sent, and once
    with the outcome. The first part is on the screen even if the second never
    comes, which is the point of printing it first.
    """
    text = document(data, notices=notices, hints=hints)
    if text:
        typer.echo(text)


def fail(message: str, *, code: str, exit_code: int, hints: Sequence[str] = ()) -> NoReturn:
    """Close the document with an error and stop with ``exit_code``.

    The error is on stdout, in the same notation as the data before it, because the
    agent acting on the output has to read why it stopped as much as what it got.
    """
    emit({"error": message, "code": code}, hints=hints)
    raise typer.Exit(code=exit_code)


class Refusal(BadParameter):
    """A request ``hsctl`` will not act on, and what to run instead.

    A usage error like any other - exit 2, nothing sent - that knows the command
    which fixes it, so the agent's next move is one call rather than a search.
    """

    def __init__(self, message: str, *, hints: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.hints = tuple(hints)


# --- the click classes ------------------------------------------------------


def _flag_names(param: Parameter) -> str:
    """How a flag is typed: ``--apply``, ``--available/--blocked``, ``-v/-V/--version``."""
    names = list(param.opts)
    if isinstance(param, TyperOption) and param.secondary_opts:
        names += list(param.secondary_opts)
    return "/".join(names)


def _value_of(param: Parameter) -> str:
    """What a flag takes after it, or nothing for an on/off flag."""
    if isinstance(param, TyperOption) and param.is_flag:
        return ""
    choices, kind = _value_type(param)
    if choices:
        return "|".join(str(choice) for choice in choices)
    return "repeatable " + kind if param.multiple else kind


def _value_type(param: Parameter) -> tuple[Sequence[Any], str]:
    """The choices a flag accepts, if it is limited to some, and its value's type name.

    typer 0.29 dropped click's ``type`` from its parameters and describes each one
    with a ``type_descriptor`` read from the annotation instead. The package allows
    typer on both sides of that change, so both shapes are read.
    """
    descriptor = getattr(param, "type_descriptor", None)
    if descriptor is not None:
        annotation = descriptor.annotation
        if get_origin(annotation) is list:
            # A repeatable flag is annotated list[str]; the help names what one
            # value is and says "repeatable" itself.
            (annotation,) = get_args(annotation)
        return descriptor.choices or (), getattr(annotation, "__name__", "text")
    click_type = getattr(param, "type", None)
    return getattr(click_type, "choices", None) or (), getattr(click_type, "name", "text")


def _default_of(param: Parameter) -> Any:
    """A flag's default as an agent would type it, ``required``, or null when it has none."""
    if param.required:
        return "required"
    default = param.default
    if default is None or callable(default):
        return None
    if isinstance(default, str | list | tuple) and not default:
        return None
    if isinstance(param, TyperOption) and param.is_flag and param.secondary_opts:
        # A paired flag left unset means neither half was typed: nothing changes.
        return None
    return cell(getattr(default, "value", default))


def _options(command: TyperCommand | TyperGroup, ctx: Context) -> list[TyperOption]:
    return [
        param
        for param in command.get_params(ctx)
        if isinstance(param, TyperOption) and not param.hidden
    ]


def _arguments(command: TyperCommand, ctx: Context) -> list[TyperArgument]:
    return [param for param in command.get_params(ctx) if isinstance(param, TyperArgument)]


def usage_line(command: TyperCommand, ctx: Context) -> str:
    """``hsctl set <listing_id> [flags]``: what a call to this command looks like."""
    pieces = [ctx.command_path]
    for argument in _arguments(command, ctx):
        name = f"<{argument.name}>"
        pieces.append(name if argument.required else f"[{name}]")
    if _options(command, ctx):
        pieces.append("[flags]")
    return " ".join(pieces)


def valid_flags(command: TyperCommand | TyperGroup, ctx: Context) -> str:
    """Every flag a command accepts, in one line, for the error that names a wrong one."""
    return ", ".join(_flag_names(option) for option in _options(command, ctx))


def _paragraphs(text: str | None) -> list[str]:
    """A docstring as paragraphs, each folded onto one line, inline markup removed."""
    if not text:
        return []
    blocks = [" ".join(block.split()) for block in text.replace("``", "`").split("\n\n")]
    return [block for block in blocks if block]


def _examples(command: TyperCommand) -> list[str]:
    """The command's examples, carried on it as its epilog, one per line."""
    return [line.strip() for line in (command.epilog or "").splitlines() if line.strip()]


class AxiCommand(TyperCommand):
    """One ``hsctl`` command: concise TOON help, and refusals that know their command."""

    def invoke(self, ctx: Context) -> Any:
        try:
            return super().invoke(ctx)
        except UsageError as error:
            # A refusal raised from a command's own body carries no context, and the
            # context is what names the command and lists its flags in the error.
            if error.ctx is None:
                error.ctx = ctx
            raise

    def format_help(self, ctx: Context, formatter: HelpFormatter) -> None:
        paragraphs = _paragraphs(self.help)
        data: dict[str, Any] = {
            "command": ctx.command_path,
            "description": paragraphs[0] if paragraphs else "",
            "usage": usage_line(self, ctx),
        }
        if len(paragraphs) > 1:
            data["notes"] = " ".join(paragraphs[1:])
        arguments = _arguments(self, ctx)
        if arguments:
            data["arguments"] = [
                {"name": argument.name, "required": argument.required, "help": argument.help}
                for argument in arguments
            ]
        data["flags"] = [
            {
                "flag": _flag_names(option),
                "value": _value_of(option),
                "default": _default_of(option),
                "help": option.help or "",
            }
            for option in _options(self, ctx)
        ]
        text = document(data)
        examples = hint_block("examples", _examples(self))
        formatter.write(text + ("\n" + examples if examples else "") + "\n")


class AxiGroup(TyperGroup):
    """The ``hsctl`` command tree, answering usage mistakes on stdout.

    Click would print a usage box on stderr and exit 2. The exit code is kept; the
    words move to stdout, as an ``error:`` naming what was wrong and a hint listing
    what the command accepts, so the correction is one call away (docs/adr/0005).
    """

    def main(
        self,
        args: Sequence[str] | None = None,
        prog_name: str | None = None,
        complete_var: str | None = None,
        standalone_mode: bool = True,
        windows_expand_args: bool = True,
        **extra: Any,
    ) -> Any:
        try:
            # Not standalone, so a usage error reaches the handler below instead of
            # being printed by click. A command's own ``typer.Exit`` comes back as
            # its exit code rather than as an exception, and is re-raised as one.
            result = super().main(
                args=args,
                prog_name=prog_name,
                complete_var=complete_var,
                standalone_mode=False,
                windows_expand_args=windows_expand_args,
                **extra,
            )
        except UsageError as error:
            if not standalone_mode:
                raise
            typer.echo(usage_error(error, root=self))
            sys.exit(error.exit_code)
        except ClickException as error:
            if not standalone_mode:
                raise
            typer.echo(document({"error": error.format_message(), "code": USAGE_CODE}))
            sys.exit(error.exit_code)
        except Abort:
            if not standalone_mode:
                raise
            typer.echo("Aborted.", err=True)
            sys.exit(1)
        if not standalone_mode:
            return result
        sys.exit(result if isinstance(result, int) else 0)

    def format_help(self, ctx: Context, formatter: HelpFormatter) -> None:
        paragraphs = _paragraphs(self.help)
        commands = [
            {"name": name, "description": (_paragraphs(command.help) or [""])[0]}
            for name, command in self.commands.items()
            if not command.hidden
        ]
        data = {
            "usage": f"{ctx.command_path} <command> [flags]",
            "description": paragraphs[0] if paragraphs else "",
            "commands": commands,
            "flags": valid_flags(self, ctx),
        }
        hints = [
            f"Run `{ctx.command_path} <command> --help` for one command's flags and examples",
            f"Run `{ctx.command_path}` for where it is pointed and whether the setup is complete",
        ]
        formatter.write(document(data, hints=hints) + "\n")


def usage_error(error: UsageError, *, root: TyperGroup) -> str:
    """A usage mistake as a stdout document: what was wrong, and how to put it right."""
    ctx = error.ctx
    command = ctx.command if ctx is not None else root
    path = ctx.command_path if ctx is not None else (root.name or "hsctl")
    hints = list(getattr(error, "hints", ()))
    if isinstance(error, NoSuchOption):
        message = f"unknown flag {error.option_name} for `{path}`"
        if error.possibilities:
            message += f"; did you mean {', '.join(sorted(error.possibilities))}?"
        if ctx is not None and isinstance(command, TyperCommand | TyperGroup):
            hints.append(f"valid flags for `{path}`: {valid_flags(command, ctx)}")
    elif isinstance(error, BadParameter) and error.param is None and error.param_hint is None:
        message = error.message
    else:
        message = error.format_message()
    if not hints and ctx is not None:
        if isinstance(command, TyperCommand):
            hints.append(f"usage: {usage_line(command, ctx)}")
            examples = _examples(command)
            if examples:
                hints.append(f"example: {examples[0]}")
        elif isinstance(command, TyperGroup):
            hints.append(f"commands: {', '.join(command.commands)}")
    if ctx is not None:
        hints.append(f"Run `{path} --help` for every flag and example")
    else:
        hints.append(f"Run `{path} <command> --help` for that command's flags and examples")
    return document({"error": message, "code": USAGE_CODE}, hints=hints)
