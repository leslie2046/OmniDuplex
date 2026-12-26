"""Run with PYTHONPATH=plugins python3 tests/test_api_tts_text.py -v."""
import sys
import unittest

from omniduplex_native.tts_text import SpeechText, spoken_text

# Input is also the expected, unchanged client transcript.
SAMPLES = [
    ("正文", "你好，欢迎！", "你好，欢迎！"),
    ("标题", "## 周末出行 🏞️\n**明天**有雨。", "周末出行\n明天有雨。"),
    ("段落", "<h2>天气</h2><p>带上<strong>雨伞</strong>。<br>注意安全。</p>", "天气\n带上雨伞。\n注意安全。"),
    ("链接", "去[帮助中心](https://example.org/a(b)?q=1)看看。", "去帮助中心看看。"),
    ("图片", "![路线图](image.png)与<img src='x' alt='车站'>", "路线图与车站"),
    ("列表", "> **准备**\n- 水\n* 伞\n+ 鞋", "准备\n水\n伞\n鞋"),
    ("行内代码", "运行 `npm test`，检查 foo_bar。", "运行 npm test，检查 foo_bar。"),
    ("代码块", "示例：\n```python\nprint(42)\n```\n运行完成。", "示例：\n运行完成。"),
    ("HTML代码", "<p>先运行 <code>ls</code>。</p><pre><code>rm -i</code></pre>结束。", "先运行 ls。\n结束。"),
    ("HTML实体", "A &amp; B，价格 &lt; 10&#x5143;。", "A & B，价格 < 10元。"),
    ("隐藏", "<style>body{}</style>你<!-- 内部 --><script>x()</script><span hidden>隐藏</span>好", "你好"),
    ("行内隐藏", '早<span style="display: none">秘密</span>上好', "早上好"),
    ("属性", '<a title="x > y" href="https://example.org">点这里</a><b aria-hidden="true">秘密</b>', "点这里"),
    ("表格", "|名称|价格|\n|:---|---:|\n|水|3 元|", ""),
    ("HTML表格", "<table><tr><td>水</td><td>3 元</td></tr></table>", ""),
    ("负数表格", "|温度|提示|\n|---|---|\n|-3℃|保暖|", ""),
    ("表格上下文", "前文。\n|商品|图|\n|---|---|\n|苹果|<img alt='苹果'>|\n后文。", "前文。\n后文。"),
    ("代码表格相邻", "上文\n~~~sh\nls\n~~~\n|甲|乙|\n|---|---|\n|丙|丁|\n下文", "上文\n下文"),
    ("嵌套表格", "上文<table><caption>标题</caption><tr><td><table><tr><td>数据</td></tr></table></td></tr></table>下文", "上文\n下文"),
    ("HTML省略单元格结束标签", "上文<table><tr><td>项目<td>数字<tr><td>水<td>3</table>下文", "上文\n下文"),
    ("未闭合表格", "保留<table><tr><td>隐藏", "保留"),
    ("未闭合代码块", "正文。\n```python\nprint(1)", "正文。"),
    ("缩进代码", "    print(42)\n\n正文。", "正文。"),
    ("分片代码", "内容。\n\n    return 42\n    代码\n\n最后一句。", "内容。\n最后一句。"),
    ("缩进表格", "  | 姓名 | 单价 |\n  | :--- | ---: |\n  | 水 | 5 |", ""),
    ("正文竖线", "命令中 A | B 表示管道。", "命令中 A | B 表示管道。"),
    ("标题与数据", "## 周末出行提醒\n\n明天有雨，请带好雨伞。", "周末出行提醒\n明天有雨，请带好雨伞。"),
    ("普通符号", "C++、AT&T", "C++、AT&T"),
    ("脚本和正文", "<p>一</p><script>console.log('no')</script><div>二</div>", "一\n二"),
    ("数字", "C#、-3.5、100%、2*3=6、3~5天、1 < 2。", "C#、-3.5、100%、2*3=6、3~5天、1 < 2。"),
    ("组合表情", "👩🏽‍💻今天🇨🇳喝☕️茶❤️", "今天喝茶"),
    ("无声", "🍜👩‍💻<script>隐藏</script>\n```js\nalert(1)\n```", ""),
    ("未闭合标签", "保留正文。<a href=\"https://invalid", "保留正文。"),
    ("未闭合链接", "看[说明](https://invalid", "看说明"),
]


class SpeechSamples(unittest.TestCase):
    def test_every_split(self):
        for name, source, expected in SAMPLES:
            with self.subTest(name=name):
                self.assertEqual(spoken_text(source), expected)
                for split in range(len(source) + 1):
                    speaker = SpeechText(markdown=True)
                    actual = speaker.feed(source[:split]) + speaker.feed(source[split:], final=True)
                    self.assertEqual(actual, expected, split)
                speaker = SpeechText(markdown=True)
                self.assertEqual("".join(speaker.feed(c) for c in source) + speaker.feed("", final=True), expected)

    def test_gfm_table_without_edge_pipes(self):
        source = "开头。\n\n商品 | 单价\n:--- | ---:\n水 | 3 元\n茶 | 5 元\n\n结尾。"
        self.assertEqual(spoken_text(source), "开头。\n结尾。")
        self.assertEqual(spoken_text("商品|单价\n---|---\n茶|5\n<p>结束。</p>"), "结束。")
        self.assertEqual(spoken_text("商品|价格\n---|---\n茶|5"), "")
        self.assertEqual(spoken_text("先看正文。\n\n    print(42)\n\n继续。"), "先看正文。\n继续。")

    def test_fragmented_compact_table_stops_at_separator(self):
        speaker = SpeechText()
        self.assertEqual(speaker.feed("项目"), "项目")  # Ambiguous plain prefix.
        speaker.feed(" | 费用\n")
        tail = "---|---\n水|3 元\n咖啡|9 元\n\n正文。"
        self.assertEqual("".join(speaker.feed(c) for c in tail), "\n正文。")

    def test_first_words_need_no_lookahead(self):
        for text in ("你好", "**你好", "<p>你好", "👋你好", "[你好", "你好<a href="):
            self.assertEqual(SpeechText(markdown=True).feed(text), "你好")

    def test_first_body_after_split_attribute_does_not_wait_for_eof(self):
        speaker = SpeechText()
        self.assertEqual(speaker.feed('<p title="long attribute'), "")
        self.assertEqual(speaker.feed('">早'), "早")

    def test_isolation(self):
        hidden = SpeechText(markdown=True)
        self.assertEqual(hidden.feed("<script>"), "")
        self.assertEqual(SpeechText(markdown=True).feed("独立请求"), "独立请求")
        self.assertEqual(hidden.feed("secret</script>正文"), "正文")


if __name__ == "__main__":
    if sys.argv[1:] == ["--preview"]:
        print(spoken_text(sys.stdin.read()))
    else:
        unittest.main()
