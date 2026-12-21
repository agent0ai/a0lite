"""Kernel contracts: extension order and overrides, config hierarchy, hierarchy-wide imports."""

import asyncio
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import commands, config, extensions, kernel, paths
from core.extensions import after, before, extensible, wrap


@extensible
def greet(name: str) -> str:
    return f"hello {name}"


@extensible
async def agreet(name: str) -> str:
    return f"hello {name}"


@extensible
async def asleep() -> None:
    await asyncio.sleep(10)


@extensible
def fail() -> None:
    raise ValueError("original")


TARGET = f"{__name__}.greet"


def clear_registry() -> None:
    extensions._before.clear()
    extensions._after.clear()
    extensions._wrap.clear()


class ExtensionsTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(clear_registry)

    def test_plain_call(self):
        self.assertEqual(greet("a"), "hello a")

    def test_extras_carry_data_between_the_extensions_of_one_call(self):
        seen = []
        before(TARGET)(lambda call: call._extras.update({"test.note": call.args[0]}))
        after(TARGET)(lambda call: seen.append(call._extras))
        greet("a")
        greet("b")
        self.assertEqual(seen, [{"test.note": "a"}, {"test.note": "b"}])  # a fresh dict per call

    def test_before_changes_input_after_changes_output(self):
        before(TARGET)(lambda call: setattr(call, "args", ("b",)))
        after(TARGET)(lambda call: setattr(call, "result", call.result + "!"))
        self.assertEqual(greet("a"), "hello b!")

    def test_side_then_order_then_load_order(self):
        seen = []
        for side, order, tag in ((after, 5, "a5"), (after, -9, "a-9"), (before, 5, "b5"), (before, 0, "b0"),
                                 (after, 0, "a0 first"), (after, 0, "a0 second")):
            side(TARGET, order)(lambda call, tag=tag: seen.append(tag))
        greet("a")
        self.assertEqual(seen, ["b0", "b5", "a-9", "a0 first", "a0 second", "a5"])

    def test_result_set_before_skips_original(self):
        before(f"{__name__}.fail")(lambda call: setattr(call, "result", "skipped"))
        self.assertEqual(fail(), "skipped")

    def test_exception_can_be_swallowed_or_raised(self):
        with self.assertRaises(ValueError):
            fail()
        after(f"{__name__}.fail")(lambda call: setattr(call, "exception", None))
        self.assertIsNone(fail())
        before(TARGET)(lambda call: setattr(call, "exception", KeyError("stop")))
        with self.assertRaises(KeyError):
            greet("a")

    def test_async_function_takes_sync_and_async_extensions(self):
        async def shout(call):
            call.result = call.result.upper()

        after(f"{__name__}.agreet")(shout)
        after(f"{__name__}.agreet")(lambda call: setattr(call, "result", call.result + "!"))
        self.assertEqual(asyncio.run(agreet("a")), "HELLO A!")

    def test_wrap_runs_around_the_function_and_its_extensions(self):
        seen = []

        def outer(call, proceed):
            seen.append("outer in")
            try:
                return proceed()
            finally:
                seen.append("outer out")  # also when an extension raised

        wrap(TARGET, order=1)(lambda call, proceed: proceed() + "!")
        wrap(TARGET)(outer)
        before(TARGET)(lambda call: seen.append("before"))
        after(TARGET)(lambda call: setattr(call, "result", call.result.upper()))
        self.assertEqual((greet("a"), seen), ("HELLO A!", ["outer in", "before", "outer out"]))
        before(TARGET)(lambda call: 1 / 0)
        self.assertRaises(ZeroDivisionError, greet, "a")
        self.assertEqual(seen[-1], "outer out")

    def test_wrap_of_an_async_function_may_proceed_again(self):
        async def twice(call, proceed):
            return await proceed() + await proceed()

        wrap(f"{__name__}.agreet")(twice)
        self.assertEqual(asyncio.run(agreet("a")), "hello ahello a")

    def test_async_extensions_see_an_interruption(self):
        seen = []
        after(f"{__name__}.asleep")(lambda call: seen.append(type(call.exception)))

        async def interrupted() -> bool:
            task = asyncio.create_task(asleep())
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.wait([task])
            return task.cancelled()  # it is raised again behind the extensions

        self.assertEqual((asyncio.run(interrupted()), seen), (True, [asyncio.CancelledError]))

    def test_messages_are_answered_one_at_a_time(self):
        order = []

        async def slow(call):
            order.append("start " + call.args[0])
            await asyncio.sleep(0.01)
            order.append("end " + call.args[0])

        after("core.kernel.message")(slow)

        async def both() -> None:
            await asyncio.gather(kernel.answer("a"), kernel.answer("b"))  # the second waits for the first

        asyncio.run(both())
        self.assertEqual(order, ["start a", "end a", "start b", "end b"])

    def test_free_text_only_unquotes_a_whole_argument(self):
        self.assertEqual(commands.literal('"a  b"'), "a  b")
        self.assertEqual(commands.literal("'--queue a'"), "--queue a")
        self.assertEqual(commands.literal('-- "literal"'), '"literal"')
        for text in ("don't split", 'say "hello"', '"one" "two"', "'unterminated"):
            self.assertEqual(commands.literal(text), text)

    def test_command_registers_and_resolves_aliases(self):
        commands.command("ping", "Ping", "p")(lambda args: f"pong {args}")
        self.assertEqual(commands.find("p").name, "ping")
        self.assertEqual(asyncio.run(commands.run("/ping x")), "pong x")
        self.assertIsNone(commands.find("nope"))


class HierarchyTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cwd = self.home / "work" / "project"
        self.enterContext(mock.patch.object(paths, "HOME", self.home / ".a0lite"))
        self.enterContext(mock.patch.object(config, "layers", None))  # a process that has read no config yet
        self.enterContext(mock.patch.dict(sys.modules))
        self.addCleanup(clear_registry)
        self.addCleanup(os.chdir, os.getcwd())

    def write(self, path: str, text: str) -> None:
        file = self.home / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def trust(self, *projects: Path) -> None:
        """As the user answers the question about what a project folder brings."""
        for project in projects:
            paths.set_trust(project, True)

    def test_another_home_is_an_instance_of_its_own(self):
        code = "import sys; sys.path.insert(0, 'a0lite'); from core import paths; print(paths.HOME, paths.personal())"
        environment = {**os.environ, "A0LITE_HOME": str(self.home / "dev")}
        said = subprocess.run([sys.executable, "-c", code], env=environment, cwd=Path(__file__).parent.parent, capture_output=True, text=True)
        self.assertEqual(said.stdout.split(), [str(self.home / "dev"), str(self.home / "dev/config/.a0lite")])

    def test_roots_closest_first_then_home_then_installation(self):
        work = self.home / "work"
        own = paths.personal()  # the user's own config for every folder: the global one
        self.assertEqual(own, self.home / ".a0lite/config/.a0lite")
        for folder in (self.cwd / ".a0lite", work / ".a0lite", own, self.home / ".a0lite/chats"):
            folder.mkdir(parents=True)
        self.assertEqual(paths.roots(self.cwd), [own, paths.ROOT])  # a project is asked about first
        self.assertEqual((paths.projects(self.cwd), paths.trust(work)), ([self.cwd, work], None))  # and `~/.a0lite` is none
        self.write("work/.a0lite/trust.json", f'{{"{work}": true}}')  # a project cannot say it of itself
        self.assertEqual(paths.roots(self.cwd), [own, paths.ROOT])
        self.trust(self.cwd, work)
        self.assertEqual(paths.roots(self.cwd), [self.cwd / ".a0lite", work / ".a0lite", own, paths.ROOT])
        mine = paths.personal(self.cwd)  # the user's own for a folder mirrors its path, and is closer than what the folder brings
        self.assertEqual(mine, self.home / f".a0lite/config/{self.cwd.relative_to('/')}/.a0lite")
        mine.mkdir(parents=True)
        self.assertEqual(paths.roots(self.cwd / "src"), [mine, self.cwd / ".a0lite", work / ".a0lite", own, paths.ROOT])
        (self.home / "AGENTS.md").write_text("")  # a folder that only instructs the agent is asked about too
        self.assertEqual(paths.projects(self.cwd), [self.cwd, work, self.home])
        self.trust(self.home)  # its AGENTS.md is read then, and `~/.a0lite` is still no project's config
        self.assertNotIn(self.home / ".a0lite", paths.roots(self.cwd))
        outside = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.assertEqual(paths.roots(outside), [own, paths.ROOT])

    def test_changes_to_roots_and_trust_wait_for_reload(self):
        self.cwd.mkdir(parents=True)
        self.assertEqual(paths.roots(self.cwd), [paths.ROOT])
        self.assertIsNone(paths.trust(self.cwd))
        self.write(".a0lite/trust.json", f'{{"{self.cwd}":true}}')
        paths.personal(self.cwd).mkdir(parents=True)
        self.assertIsNone(paths.trust(self.cwd))
        self.assertEqual(paths.roots(self.cwd), [paths.ROOT])

    def test_init_gives_a_directory_its_own_config_and_info_says_what_applies(self):
        self.cwd.mkdir(parents=True)
        os.chdir(self.cwd)
        extensions.load()
        import extensions.commands as bundled
        import extensions.header as header
        import extensions.info as info

        written = []
        before("core.ui.write")(lambda call: setattr(call, "result", written.append(call.args[0])))
        mine, shared = paths.personal(self.cwd), self.cwd / ".a0lite"
        self.assertEqual(config.closest(), paths.personal())  # nothing here yet: settings are global
        bundled.init("")
        self.assertTrue((mine / "extensions").is_dir() and not shared.exists())  # the user's own, and nothing in the project
        said = f"Directory specific configuration initialized for {self.cwd}.\nConfig files stored in {mine}\nCurrent configs hierarchy:\n - {self.cwd} (read-write)"
        self.assertEqual((written[-1], config.closest()), (said, mine))
        bundled.init("shared")
        self.assertTrue((shared / "skills").is_dir() and paths.trust(self.cwd))  # made by the user: no question
        self.assertEqual(paths.roots(), [mine, shared, paths.ROOT])
        self.assertEqual([header.name(root) for root in (paths.personal(), mine, shared)], ["~", str(self.cwd), str(shared)])
        os.chdir(self.home)  # where `.a0lite` is A0 Lite's own: the global root is its config
        bundled.init("")
        self.assertTrue(written[-1].endswith(f"Config files stored in {paths.personal()}\nCurrent configs hierarchy:\n - ~ (read-write)"))
        self.assertRaises(FileExistsError, bundled.init, "shared")
        self.assertFalse(paths.personal(self.home).exists() or (paths.HOME / "skills").exists())
        os.chdir(self.cwd)
        rows = info.info()
        roots = [f"{paths.ROOT} (read)", f"{paths.personal()} (read)", f"{shared} (read)", f"{mine} (read-write)"]
        self.assertEqual(rows["Configs hierarchy, the last has the last word"], roots)
        self.assertIn("a0lite/goal 0.1.0", rows["Plugins"])
        info.show("")
        self.assertIn(f"  {shared} (read)", written)

    def test_load_merges_levels_and_closest_file_wins(self):
        self.write(".a0lite/config/.a0lite/extensions/same.py", "LEVEL = 'home'")
        self.write(".a0lite/config/.a0lite/extensions/_private.py", "raise RuntimeError('underscore files are not loaded')")
        self.write("work/project/.a0lite/extensions/same.py", "LEVEL = 'project'")
        self.write(".a0lite/config/.a0lite/plugins/acme/tools/helpers/crypto.py", "KEY = 42")
        self.write(".a0lite/config/.a0lite/plugins/acme/tools/extensions/ext.py", "from ..helpers import crypto\nKEY = crypto.KEY")
        self.trust(self.cwd)
        os.chdir(self.cwd)
        extensions.load()

        import plugins.acme.tools.helpers.crypto

        self.assertEqual(plugins.acme.tools.helpers.crypto.KEY, 42)
        self.assertEqual(sys.modules["plugins.acme.tools.extensions.ext"].KEY, 42)
        self.assertEqual(sys.modules["extensions.same"].LEVEL, "project")
        self.assertIn("extensions.commands", sys.modules)  # bundled extensions load from the installation
        self.assertNotIn("extensions._private", sys.modules)

    def test_every_part_of_a_config_root_works_from_deep_inside_nested_roots(self):
        self.enterContext(mock.patch.dict(os.environ, HOME=str(self.home)))
        order = "from core.extensions import after\nafter('core.kernel.start')(lambda call: call._extras.setdefault('seen', []).append('{}'))"
        for level, root in (("home", ".a0lite/config/.a0lite"), ("work", "work/.a0lite"), ("project", "work/project/.a0lite")):
            self.write(f"{root}/extensions/order_{level}.py", order.format(level))
            self.write(f"{root}/extensions/same.py", f"from . import _helper\nLEVEL = '{level}'\nHELPER = _helper.LEVEL")
            self.write(f"{root}/prompts/compaction.md", f"compaction of {level}")
            self.write(f"{root}/skills/shared/SKILL.md", f"---\ndescription: {level}\n---")
            self.write(f"{root}/skills/{level}/SKILL.md", "")
            self.write(f"{root}/config.json", f'{{"model": "{level}", "levels": {{"{level}": true}}}}')
            self.write(f"{root}/.env", f"A0_TEST_LEVEL={level}\nA0_TEST_{level.upper()}=1")
            self.write(f"{root}/AGENTS.md", level)
        self.write(".a0lite/config/.a0lite/extensions/_helper.py", "LEVEL = 'home'")  # a helper further away serves a closer sibling
        self.write(".a0lite/config/.a0lite/prompts/system.md", "system of home")
        self.write("work/.a0lite/plugins/acme/tools/extensions/ext.py", "LOADED = True")
        self.write("work/.a0lite/plugins/acme/tools/skills/shared/SKILL.md", "---\ndescription: plugin\n---")
        self.write("work/.a0lite/plugins/acme/tools/skills/plugged/SKILL.md", "")
        deep = self.cwd / "src" / "deep"
        deep.mkdir(parents=True)
        self.trust(self.cwd, self.home / "work")
        os.chdir(deep)
        extensions.load()
        import extensions.chat as chat
        import extensions.context as context
        import extensions.skills as skills
        from core import kernel

        same = sys.modules["extensions.same"]
        self.assertEqual((same.LEVEL, same.HELPER), ("project", "home"))
        self.assertTrue(sys.modules["plugins.acme.tools.extensions.ext"].LOADED)
        seen = []
        after("core.kernel.start", order=1)(lambda call: seen.extend(call._extras["seen"]))
        self.addCleanup(chat.end)
        asyncio.run(kernel.start())
        self.assertEqual(seen, ["home", "work", "project"])  # at equal order the closer level runs later
        self.assertEqual((config.prompt("system"), config.prompt("compaction")), ("system of home", "compaction of project"))
        self.assertIn("{tools}", config.prompt("tools"))  # the installation's, where no root has one
        found = skills.discover()
        self.assertEqual(found["shared"].description, "project")
        self.assertEqual(found["plugged"].path, self.home / "work/.a0lite/plugins/acme/tools/skills/plugged/SKILL.md")
        self.assertLessEqual({"home", "work", "project", "a0lite_docs"}, set(found))
        settings = config.load()
        self.assertEqual((settings["model"], settings["levels"]), ("project", {"home": True, "work": True, "project": True}))
        self.assertIn("openrouter", settings["providers"])  # the bundled config is the furthest level
        self.assertEqual(config.closest(), paths.personal(self.cwd))  # never the project folder itself
        variables = config.env()
        self.assertEqual((variables["A0_TEST_LEVEL"], variables["A0_TEST_HOME"]), ("project", "1"))
        self.assertEqual([file.read_text() for file in context.files()], ["project", "work", "home"])


class OutputTest(unittest.TestCase):
    def test_compact_counts(self):
        from core import ui

        for count, text in (
            (0, "0"), (7, "7"), (999, "999"), (1000, "1.0K"), (1050, "1.1K"),
            (9949, "9.9K"), (9950, "10K"), (10_500, "11K"), (999_499, "999K"),
            (999_500, "1.0M"), (3_706_000, "3.7M"), (10**9, "1.0B"), (10**12, "1.0T"), (10**15, "1.0Q"), (10**18, "1e+18"),
        ):
            self.assertEqual(ui.number(count), text, count)

    def test_marks_are_written_only_where_output_is_laid_out_and_marked_text_goes_out_whole(self):
        from core import ui

        class Stream(list):
            write, flush = list.append, lambda self: None

        self.enterContext(mock.patch.object(ui, "midline", False))
        with mock.patch.object(sys, "stdout", Stream()) as out:
            ui.write(f"row{ui.CUT} 9s")
            ui.write("**a**\nb", mark="md")
            self.assertEqual(out, ["row 9s\n", "**a**\nb\n"])  # nobody lays it out: as it is
        with mock.patch.object(sys, "stdout", Stream()) as out, mock.patch.object(ui, "marked", True):
            ui.write("half", end="")
            ui.write("**a**\nb", mark="md")  # in one piece, on lines of its own
            ui.write(f"row{ui.CUT} 9s")
            self.assertEqual(out, ["half", "\n", "\x1b_md\x1b\\**a**\nb\n", "row\x1b_\x1b\\ 9s\n"])
            self.assertEqual((ui.MARK.match(out[2])[1], ui.MARK.match(out[3])), ("md", None))


if __name__ == "__main__":
    unittest.main()
