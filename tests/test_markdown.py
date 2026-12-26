import os
import unittest


@unittest.skipUnless(os.environ.get("LCHAT_TEST_UI"), "Требуется графический сеанс")
class TestMarkdown(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from lchat.ui import Adw
        from lchat import markdown
        Adw.init()
        cls.md = markdown

    def test_blocks_and_stream(self):
        rendered = self.md.Markdown()
        rendered.update("## Заголовок\n\n```python\nprint(")
        title = rendered.get_first_child()
        rendered.update("""## Заголовок

```python
print("тест")
```

| A | B |
|---|---|
| 1 | 2 |

1. **Раз**
2. Два
   - [x] готово

> Ссылка: [тест](https://example.com?a=1&b=2) и `x < y`
""")
        self.assertIs(rendered.get_first_child(), title)
        self.assertEqual([t["type"] for t in rendered.rendered],
                         ["heading", "block_code", "table", "list", "block_quote"])

    def test_reasoning_markdown(self):
        from lchat.conversation import Answer

        message = {"model": "Test", "content": "", "thinking": "## Plan\n\nCheck **this"}
        answer = Answer(message, True, None)
        thinking = answer.thinking
        heading = thinking.get_first_child()
        self.assertEqual(heading.get_text(), "Plan")
        answer.disclosure.set_expanded(False)
        message["thinking"] += "** and `that`.\n\n- A\n- B\n\n```python\nprint(42)\n```"
        answer.update(message)
        self.assertIs(thinking.get_first_child(), heading)
        self.assertFalse(answer.disclosure.get_expanded())
        self.assertEqual(heading.get_next_sibling().get_text(), "Check this and that.")
        self.assertEqual([t["type"] for t in thinking.rendered], ["heading", "paragraph", "list", "block_code"])
        self.assertTrue(thinking.get_last_child().has_css_class("code-frame"))
        message["content"] = "Done"
        saved = Answer(message, False, None)
        self.assertEqual(saved.thinking.rendered, thinking.rendered)
        self.assertEqual(saved.body.get_first_child().get_text(), "Done")

    def test_streaming_paragraph_can_become_markdown(self):
        rendered = self.md.Markdown(streaming=True)
        text = "plain " * 500
        rendered.update(text)
        first = rendered.get_first_child()
        rendered.update(text + "more")
        self.assertIs(rendered.get_first_child(), first)
        self.assertTrue(first.get_last_child().get_text().endswith("more"))
        rendered.update(text + "more **bold**")
        self.assertEqual(rendered.get_first_child().get_text(), text + "more bold")

    def test_code_blocks_have_colors_regardless_of_line_count(self):
        self.assertIn("foreground", self.md.highlight("print(42)", "python"))
        self.assertIn("foreground", self.md.highlight("if x < 42:\n    print(x)", "python"))
        self.assertEqual(self.md.highlight("x < y", ""), "x &lt; y")
        self.assertEqual(self.md.highlight("<foo>\nbar", "bad-name-000"), "&lt;foo&gt;\nbar")

    def test_inline_code_stays_neutral(self):
        markup = self.md.inline(self.md.parse("**Раз** и `x < y`"))
        self.assertEqual(markup, "<b>Раз</b> и <tt>x &lt; y</tt>")

    def test_shell_commands_and_flags(self):
        for language in ("bash", "Bash", "sh", "shell", "zsh"):
            with self.subTest(language=language):
                markup = self.md.highlight("ls -la /tmp", language)
                self.assertIn(">ls</span>", markup)
                self.assertIn(">-la</span>", markup)
                self.assertTrue(markup.endswith(" /tmp"))
        self.assertEqual(self.md.inline(self.md.parse("`ls -la`")), "<tt>ls -la</tt>")

    def test_shell_pipeline_and_last_line(self):
        source = 'LANG=C cat "$FILE" | sort -u && grep "<tag>" > out\nsudo apt update # тест'
        markup = self.md.highlight(source, "bash")
        for token in ("cat", "$FILE", "|", "sort", "-u", "&amp;&amp;", "grep", "sudo", "apt", "# тест"):
            self.assertIn(f">{token}</span>", markup)
        self.assertEqual(self.md.rich(markup).get_text(), source)
        prompt = self.md.highlight("$ ollama list", "shell-session")
        self.assertIn(">ollama</span>", prompt)
        self.assertEqual(self.md.rich(prompt).get_text(), "$ ollama list")

    def test_escaped(self):
        text = self.md.inline(self.md.parse('<b>test</b> [file](file:///tmp/x) [web](https://example.org)'))
        self.assertNotIn("<b>", text)
        self.assertNotIn("file://", text)
        self.assertIn('href="https://example.org"', text)
