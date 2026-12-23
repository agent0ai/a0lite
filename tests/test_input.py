"""Input box logic that needs no terminal: wrapping, row movement, keys and editing."""

import importlib.util
import unittest

from core import commands, extensions, paths

spec = importlib.util.spec_from_file_location("input_box", paths.ROOT / "extensions" / "input.py")
box_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(box_module)
Box, press, insert, wrap, rows = (getattr(box_module, name) for name in ("Box", "press", "insert", "wrap", "rows"))


def typed(*steps: str, width: int = 80) -> Box:
    """A box after typing text and pressing keys; a step starting with `<` is a key name."""
    box = Box(width=width)
    for step in steps:
        press(box, step[1:-1]) if step.startswith("<") else insert(box, step)
    return box


class InputTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(extensions._before.clear)
        self.addCleanup(extensions._after.clear)
        self.addCleanup(extensions._wrap.clear)

    def test_wrap_breaks_after_spaces_or_inside_long_words(self):
        self.assertEqual(wrap("aaaa bbbb cc", 9), [0, 5])
        self.assertEqual(wrap("abcdefghijkl", 5), [0, 5, 10])
        self.assertEqual(wrap("abcde", 5), [0, 5])  # a full row gets an empty one for the cursor
        self.assertEqual(wrap("\x1b[1maaaa\x1b[0m bbbb cc", 9), [0, 13])  # color codes take no room
        self.assertEqual(wrap("日本語日本語", 5), [0, 2, 4])  # wide characters take two columns
        self.assertEqual(rows("aaaa bbbb cc\n\nx", 9), [(0, 5), (5, 12), (13, 13), (14, 15)])

    def test_up_and_down_move_by_rendered_row(self):
        box = typed("aaaa bbbb cc", "<left>", "<up>", width=9)
        self.assertEqual(box.cursor, 4)  # same column, one row up
        press(box, "up")
        self.assertEqual(box.cursor, 0)  # first row: to the first character
        press(box, "down")
        press(box, "down")
        self.assertEqual(box.cursor, 12)  # last row: to the last character

    def test_selection_and_word_keys(self):
        self.assertEqual(typed("hello world", "<shift+ctrl+left>", "X").text, "hello X")
        self.assertEqual(typed("one two three", "<ctrl+backspace>").text, "one two ")
        self.assertEqual(typed("one two", "<ctrl+up>", "<ctrl+delete>").text, " two")
        self.assertEqual(typed("ab", "<shift+left>", "<backspace>").text, "a")
        self.assertEqual(typed("a\tb\r\nc").text, "a    b\nc")

    def test_ctrl_k_deletes_to_line_end_then_joins_lines(self):
        box = typed("abc\ndef", "<ctrl+up>", "<right>", "<ctrl+k>")
        self.assertEqual(box.text, "a\ndef")
        press(box, "ctrl+k")
        self.assertEqual(box.text, "adef")
        press(box, "undo")
        self.assertEqual(box.text, "a\ndef")

    def test_enter_submits_and_cancel_clears_then_ends(self):
        self.assertFalse(typed("  ", "<enter>").done)
        box = typed("hi", "<newline>", "there", "<enter>")
        self.assertEqual((box.done, box.result), (True, "hi\nthere"))
        box = typed("draft", "<cancel>")
        self.assertEqual((box.done, box.text), (False, ""))
        press(box, "cancel")
        self.assertEqual((box.done, box.result), (True, None))

    def test_undo_redo_groups_words_and_restores_selection(self):
        undo, redo = box_module.KEYS["\x1a"], box_module.KEYS["\x19"]
        box = typed(*"one two")
        press(box, undo)
        self.assertEqual((box.text, box.cursor), ("one ", 4))
        self.assertEqual(box_module.hints(box), ["↵ Send", "⇧↵ Line", "^Z Undo", "^Y Redo"])
        press(box, redo)
        press(box, "shift+ctrl+left")
        insert(box, "paste\ntext")
        press(box, undo)
        self.assertEqual((box.text, box.cursor, box.anchor), ("one two", 4, 7))
        press(box, box_module.KEYS["\x1b[122;6u"])
        self.assertEqual((box.text, box.cursor, box.anchor), ("one paste\ntext", 14, None))
        press(box, "cancel")
        press(box, undo)
        self.assertEqual(box.text, "one paste\ntext")
        insert(box, "!")
        press(box, redo)
        self.assertEqual(box.text, "one paste\ntext!")

    def test_undo_is_bounded_and_skips_secrets(self):
        box = Box()
        for _ in range(101):
            insert(box, "ab")
        for _ in range(101):
            press(box, "undo")
        self.assertEqual(box.text, "ab")
        secret = Box(label="Key", secret=True)
        insert(secret, "private")
        press(secret, "cancel")
        press(secret, "undo")
        self.assertEqual((secret.text, secret.undo, box_module.hints(secret)), ("", [], []))

    def test_paste_and_cursor_moves_break_a_word(self):
        box = typed(*"abc", "<left>", "X")
        insert(box, "Y", paste=True)
        insert(box, "Z")
        for expected in ["abXYc", "abXc", "abc", ""]:
            press(box, "undo")
            self.assertEqual(box.text, expected)

    def test_history_is_reached_from_the_edges(self):
        self.assertEqual(box_module.hints(Box()), ["/ Commands"])
        box = typed("draft", "<ctrl+up>")
        box.history = ["first", "second"]
        press(box, "up")
        self.assertEqual(box.text, "second")
        press(box, "undo")
        self.assertEqual(box.text, "second")
        press(box, "up")
        self.assertEqual(box.text, "first")
        for _ in range(4):  # each entry: to its last character, then on to the next
            press(box, "down")
        self.assertEqual(box.text, "draft")
        press(box, "undo")
        self.assertEqual(box.text, "")
        self.assertEqual(box_module.hints(box), ["/ Commands", "↑ Previous", "^Y Redo"])
        press(box, "redo")
        self.assertEqual(box.text, "draft")
        self.assertEqual(box_module.hints(box), ["↵ Send", "⇧↵ Line", "^Z Undo"])

    def test_recalled_command_leaves_arrows_to_history_until_edited(self):
        commands.command("hello", "Say hello")(lambda args: None)
        box = Box(history=["first", "/hello"])
        press(box, "up")
        press(box, "up")
        self.assertEqual(box.text, "first")
        press(box, "down")
        press(box, "down")
        self.assertEqual(box.text, "/hello")
        self.assertEqual(box_module.completions(box), [])
        press(box, "backspace")
        self.assertEqual(box_module.completions(box), [("/hello", "Say hello")])

    def test_menu_filters_picks_and_completes(self):
        commands.command("hello", "Say hello", "hi")(lambda args: None)
        commands.command("help", "List commands")(lambda args: None)
        self.assertEqual(box_module.completions(Box("/he")), [("/hello", "Say hello"), ("/help", "List commands")])
        self.assertEqual(box_module.completions(Box("/hi")), [("/hi", "Say hello")])
        self.assertEqual(typed("/he", "<tab>").text, "/hello")
        self.assertEqual(typed("/he", "<tab>", "<undo>").text, "/he")
        self.assertEqual(typed("/he", "<down>", "<down>", "<enter>").result, "/help")
        self.assertEqual(typed("/he", "<up>", "<enter>").result, "/help")
        commands.command("goal", "Set a goal", "aim", options={"pause": "Rest", "pick": "Choose", "resume": "Go on"})(lambda args: None)
        self.assertEqual(box_module.completions(Box("/goal")), [("/goal", "Set a goal")])  # the options come with the space
        self.assertEqual(box_module.completions(Box("/aim p")), [("pause", "Rest"), ("pick", "Choose")])  # by an alias too
        self.assertEqual((box_module.completions(Box("/goal fix this")), box_module.completions(Box("/help "))), ([], []))
        self.assertEqual(typed("/goal r", "<tab>").text, "/goal resume")  # an option takes the place of its word only
        self.assertEqual(typed("/goal ", "<down>", "<down>", "<enter>").result, "/goal pick")
        self.assertEqual(typed("/goal ", "<enter>").result, "/goal ")  # nothing is picked until asked for

    def test_dialog_can_take_keys_before_the_box_does(self):
        seen = []
        box = Box(label="List", choices=[("a", ""), ("b", "")], on_key=lambda box, key: seen.append(key) or key != "down")
        for key in ("left", "down"):
            press(box, key)
        insert(box, " ")
        self.assertEqual((seen, box.pick, box.text), (["left", "down", " "], 1, ""))  # only Down was left to the box

    def test_highlighted_entry_shows_its_description_in_full_within_the_height(self):
        long = "one two three four five six seven eight nine ten eleven twelve"
        box = Box(label="List", choices=[(f"n{i}", long if i % 2 else "short") for i in range(12)])
        shown = lambda height=6, columns=31: [box_module.CODE.sub("", text).rstrip("│┃").rstrip() for _, text in box_module.listing(box, columns, height)]
        cut = " n1   one two three four fiv…"
        self.assertEqual(shown()[:3], [" n0   short", cut, " n2   short"])  # not highlighted: one row, cut off
        press(box, "down")
        full = [" n1   one two three four", "      five six seven eight", "      nine ten eleven twelve"]
        self.assertEqual(shown(), [" n0   short", *full, " n2   short", " n3   one two three four fiv…"])  # entries below gave up two rows
        for key in ["down"] * 11 + ["up"] * 12:  # through the list and back: never higher or wider than allowed, the highlight in view and in full
            press(box, key)
            drawn, at = shown(), box.pick
            self.assertTrue(len(drawn) <= 6 and all(len(row) <= 29 for row in drawn), drawn)
            row = next(i for i, row in enumerate(drawn) if row[1:].startswith(f"n{at} "))
            self.assertEqual(" ".join(row[6:] for row in drawn[row : row + (3 if at % 2 else 1)]), long if at % 2 else "short")
        self.assertEqual(shown()[1], cut)  # at the start again, and the first entry is short
        box.pick = 11  # the last one: the entries above give up their rows
        self.assertEqual(shown()[-4:], [" n10  short", " n11  one two three four", *full[1:]])
        box.pick = 1
        self.assertEqual(shown(height=2), [" n1   one two three four", full[1]])  # at most half of the height on top of its row
        self.assertEqual(shown(columns=21)[:2], [" n0   short", " n1   one two thre…"])  # too narrow to read in: cut off as the others
        box.choices = box.choices[:2]
        self.assertEqual(shown(height=20), [" n0  short", " n1  one two three four five", "     six seven eight nine", "     ten eleven twelve"])  # a short list just grows
        self.assertNotIn("│", "".join(text for _, text in box_module.listing(box, 30, 20)))  # and all of it is in view: no scrollbar
        box = Box(label="List", choices=[(f"n{i}", "") for i in range(12)])
        bars = lambda: "".join("#" if box_module.style("thumb") in text.rsplit("\x1b[", 1)[-1] else "." for _, text in box_module.listing(box, 30, 6))
        seen = [bars()] + [press(box, "down") or bars() for _ in range(11)]  # a scrollbar in the last column, moving with the list
        self.assertEqual((seen[0], seen[5], seen[8], seen[11]), ("###...", "###...", ".###..", "...###"))
        self.assertTrue(all(used == 30 and box_module.CODE.sub("", text)[-2:] in (" │", " ┃") for used, text in box_module.listing(box, 30, 6)))

    def test_dialog_picks_one_of_its_choices(self):
        box = Box(label="Fruit", choices=[("apple", "red"), ("banana", "yellow"), ("cherry", "red")])
        self.assertEqual(box_module.completions(box), box.choices)
        press(box, "enter")
        self.assertEqual(box.result, "apple")  # the first entry is highlighted from the start
        box = Box(label="Fruit", choices=box.choices)
        insert(box, "RED ch")  # every word must be found, in the text or the description
        self.assertEqual(box_module.completions(box), [("cherry", "red")])
        insert(box, "x")
        press(box, "enter")
        self.assertFalse(box.done)  # nothing matches, nothing to choose
        press(box, "escape")
        self.assertEqual((box.done, box.result), (True, None))

    def test_output_is_laid_out_for_the_window_wrapped_or_cut(self):
        layout, cut = box_module.layout, box_module.ui.CUT
        self.assertEqual(layout("aaaa bbbb cc\n\nx", 9), ["aaaa ", "bbbb cc", "", "x"])  # wrapped at spaces
        self.assertEqual(layout(f"aaaa bbbb cc{cut} 9s\nshort{cut}", 9), ["aaaa …\x1b[0m 9s", "short"])  # cut, what is behind kept
        self.assertEqual(layout(f"\x1b[2maaaa bbbb\x1b[0m{cut}", 6), ["\x1b[2maaaa …\x1b[0m"])  # color codes take no room
        self.assertEqual(layout("aaaa bbbb cc", 9, "mine"), ["aaaa ", "bbbb cc"])  # a mark nobody owns
        extensions.before("input_box.layout")(lambda call: call.args[2] == "mine" and setattr(call, "result", [call.args[0].upper()]))
        self.assertEqual(layout("aaaa bbbb cc", 9, "mine"), ["AAAA BBBB CC"])  # its owner lays the text out


if __name__ == "__main__":
    unittest.main()
