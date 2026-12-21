"""Skills and AGENTS.md files across the config hierarchy."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import config, extensions, paths


class SkillsTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cwd = self.home / "work" / "project"
        self.enterContext(mock.patch.dict(os.environ, HOME=str(self.home)))
        self.enterContext(mock.patch.object(paths, "HOME", self.home / ".a0lite"))
        self.enterContext(mock.patch.object(config, "layers", None))  # a process that has read no config yet
        self.enterContext(mock.patch.dict(sys.modules))
        self.addCleanup(extensions._before.clear)
        self.addCleanup(extensions._after.clear)
        self.addCleanup(extensions._wrap.clear)
        self.addCleanup(os.chdir, os.getcwd())
        paths.set_trust(self.cwd, True)
        extensions.load()

    def write(self, path: str, text: str = "") -> Path:
        file = self.home / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        return file

    def test_closest_skill_wins_and_frontmatter_is_read(self):
        import extensions.skills as skills

        self.write(".a0lite/config/.a0lite/skills/pdf/SKILL.md", "---\nname: PDF\ndescription: far\n---\nbody")
        self.write(".a0lite/config/.a0lite/skills/pdf/nested/SKILL.md", "---\nname: Nested\n---")
        self.write(".a0lite/config/.a0lite/skills/plain/SKILL.md", "no frontmatter")
        self.write(".a0lite/config/.a0lite/plugins/acme/tools/skills/pdf/SKILL.md", "---\ndescription: plugin\n---")
        self.write(".a0lite/config/.a0lite/plugins/acme/tools/skills/long/SKILL.md", f"---\ndescription: >\n  two\n  lines {'x' * 600}\n---")
        near = self.write("work/project/.a0lite/skills/pdf/SKILL.md", '---\nname: PDF\ndescription: "near: yes"\n---')
        os.chdir(self.cwd)
        extensions.load()  # the plugins that are on are found at boot
        found = {name: skill for name, skill in skills.discover().items() if not skill.path.is_relative_to(paths.ROOT)}
        self.assertEqual(sorted(found), ["long", "pdf", "plain"])
        self.assertTrue(found["long"].description.startswith("two lines xxx"))
        self.assertEqual(len(found["long"].description), 500)
        self.assertEqual((found["pdf"].path, found["pdf"].description), (near, "near: yes"))
        self.assertEqual((found["plain"].title, found["plain"].description), ("plain", ""))
        with mock.patch.dict(skills.skills, found, clear=True):
            self.assertIn(f"{near} | PDF | near: yes", skills.listing().splitlines())

    def test_shared_skills_follow_folder_trust_and_precedence(self):
        import extensions.skills as skills

        home = self.write(".agents/skills/shared/SKILL.md")
        parent = self.write("work/.agents/skills/shared/SKILL.md")
        os.chdir(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertEqual(skills.discover()["shared"].path, home)
        global_skill = self.write(".a0lite/config/.a0lite/skills/shared/SKILL.md")
        self.cwd.mkdir()
        os.chdir(self.cwd)
        self.assertEqual(paths.projects(), [self.cwd.parent])
        self.assertEqual(skills.discover()["shared"].path, global_skill)
        paths.set_trust(self.cwd.parent, True)
        self.assertEqual(paths.roots(), [paths.personal(), paths.ROOT])
        self.assertEqual(skills.discover()["shared"].path, parent)
        self.write("work/.a0lite/skills/shared/SKILL.md")
        near = self.write("work/project/.agents/skills/shared/SKILL.md")
        self.assertEqual(skills.discover()["shared"].path, parent)  # roots stay fixed until reload
        paths.hierarchy.cache_clear()
        self.assertEqual(skills.discover()["shared"].path, near)
        native = self.write("work/project/.a0lite/skills/shared/SKILL.md")
        paths.hierarchy.cache_clear()
        self.assertEqual(skills.discover()["shared"].path, native)
        native.write_text("---\ndisable-model-invocation: true\n---")
        self.assertNotIn("shared", skills.discover())  # no farther copy leaks through

    def test_agents_files_of_cwd_parents_and_config_roots(self):
        import extensions.context as context

        outside = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        expected = [
            self.write("work/project/.a0lite/AGENTS.md", "project config"),
            self.write("work/project/AGENTS.md", "project"),
            self.write("AGENTS.md", "home"),
            self.write(".a0lite/config/.a0lite/AGENTS.md", "user config"),
        ]
        found = [file for file in context.files(self.cwd) if file.is_relative_to(self.home)]
        self.assertEqual(found, [expected[0], expected[1], expected[3]])  # the home folder's own is not trusted yet
        paths.set_trust(self.home, True)
        mine = self.write(f"{paths.personal(self.cwd).relative_to(self.home)}/AGENTS.md", "mine")  # the user's own for the project
        found = [file for file in context.files(self.cwd) if file.is_relative_to(self.home)]
        self.assertEqual(found, [mine, expected[0], expected[1], expected[2], expected[3]])  # the global one is the furthest
        self.assertEqual([f for f in context.files(outside) if f.is_relative_to(self.home)], [expected[3]])
        os.chdir(self.cwd)
        import extensions.agent as agent
        import extensions.skills as skills

        with mock.patch.dict(skills.skills, {"pdf": skills.Skill(Path("/s/pdf/SKILL.md"), "PDF", "Read PDFs")}, clear=True):
            prompt = agent.system_prompt()
        self.assertTrue(prompt.startswith(config.prompt("system")))
        self.assertLess(prompt.index("<context>"), prompt.index("\n/s/pdf/SKILL.md | PDF | Read PDFs\n</skills>"))
        self.assertTrue(context.text().endswith(f'<file path="{mine}">\nmine\n</file>'))
        self.assertTrue(prompt.endswith(f"\n\n<cwd>\n{self.cwd}\n</cwd>"))
        import extensions.chat as chat

        chat.new()  # a chat notes what its system prompt holds, and is told what is no longer so
        self.addCleanup(chat.meta.clear)
        self.addCleanup(agent.attachments.clear)
        with mock.patch.object(agent, "sections", wraps=agent.sections) as sections:
            self.assertIn(context.text(), agent.opening()["content"])
            sections.assert_called_once()
        agent.renew()
        self.assertEqual((sorted(chat.meta["sections"]), agent.attachments), (["context", "cwd", "date", "image"], []))
        expected[1].write_text("project, changed")
        os.chdir(self.cwd.parent)
        agent.renew()
        changed = [part["text"] for part in agent.attachments]
        self.assertTrue(changed[0].startswith(agent.CHANGED.format(name="context")) and "project" not in changed[0])
        self.assertEqual(changed[1], agent.CHANGED.format(name="cwd") + f"\n\n<cwd>\n{self.cwd.parent}\n</cwd>")
        agent.renew()
        self.assertEqual(len(agent.attachments), 2)  # told once
        with mock.patch.object(context, "text", return_value=""):
            agent.renew()
        self.assertEqual(agent.attachments[2]["text"], agent.GONE.format(name="context"))
