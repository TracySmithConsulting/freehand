"""FreeHand's replies are shown with their formatting: clickable links (Tracy,
13 Dec 2026: the workbench's link to her knitting calculator couldn't be
clicked), bold, headings, lists and paragraphs, instead of plain text with
**stars**. Built from elements, never HTML, so a reply can't add markup."""
import json
import re
import shutil
import subprocess
from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "freehand" / "static" / "index.html"

# Just enough of a page for the formatter, and a way to print what it made.
FAKE_DOCUMENT = """
function Node(tag) { this.tagName = tag.toUpperCase(); this.children = []; this.attrs = {}; }
Node.prototype.appendChild = function(c) { this.children.push(c); return c; };
Node.prototype.setAttribute = function(k, v) { this.attrs[k] = v; };
Object.defineProperty(Node.prototype, 'lastChild', {get: function() { return this.children[this.children.length - 1]; }});
Object.defineProperty(Node.prototype, 'textContent', {
  set: function(t) { this.children = t ? [{text: String(t)}] : []; }});
var document = {
  createTextNode: function(t) { return {text: t}; },
  createElement: function(tag) { return new Node(tag); }
};
var window = {};
function show(n) {
  if (n.text !== undefined) return n.text;
  var tag = n.tagName.toLowerCase(), attrs = '';
  ['href', 'target', 'rel', 'start'].forEach(function(k) {
    var v = n.attrs[k] !== undefined ? n.attrs[k] : n[k];
    if (v !== undefined) attrs += ' ' + k + '="' + v + '"';
  });
  if (tag === 'br') return '<br>';
  return '<' + tag + attrs + '>' + n.children.map(show).join('') + '</' + tag + '>';
}
"""


def shown(text):
    source = PAGE.read_text(encoding="utf-8")
    start = source.index("      var REPLY_INLINE")
    end = source.index("      window.fillReply = fillReply;")
    node = shutil.which("node")
    assert node, "This test needs Node.js (https://nodejs.org) to check the page's scripts."
    script = (FAKE_DOCUMENT + source[start:end] + "var el = fillReply(new Node('div'), " + json.dumps(text) + ");"
              "console.log(JSON.stringify(el.children.map(show).join('')));")
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True, encoding="utf-8")
    return json.loads(out.stdout)


LINK = ' target="_blank" rel="noopener noreferrer"'


def test_a_workbench_link_can_be_clicked():
    url = "http://localhost:8000/workbench-view/eyJwIjoib3duZXIifQ.0c4db3ca/index.html"
    assert shown(f"The link to see it:\n{url}\n\nIt opens on this computer.") == (
        f'<p>The link to see it:<br><a href="{url}"{LINK}>{url}</a></p><p>It opens on this computer.</p>')


def test_punctuation_after_a_link_isnt_part_of_it():
    out = shown("See https://example.com/a?download=1. Or (https://example.com/b), or **https://x.org/c**")
    assert re.findall(r'href="([^"]+)"', out) == [
        "https://example.com/a?download=1", "https://example.com/b", "https://x.org/c"]
    assert out.startswith("<p>See <a") and "</a>. Or (<a" in out and "<strong><a" in out


def test_bold_italics_code_and_named_links():
    assert shown("**Example:** a 20 cm square, *roughly*, uses `48` stitches. [Open it](https://x.org/p)") == (
        "<p><strong>Example:</strong> a 20 cm square, <em>roughly</em>, uses <code>48</code> stitches. "
        f'<a href="https://x.org/p"{LINK}>Open it</a></p>')
    assert shown("2 * 3 * 4 and a lone * star") == "<p>2 * 3 * 4 and a lone * star</p>"


def test_headings_sit_under_freehands_reply():
    assert shown("# Your calculator\n## How it works\n### Details\nText") == (
        "<h4>Your calculator</h4><h4>How it works</h4><h5>Details</h5><p>Text</p>")


def test_lists_and_numbered_steps():
    out = shown("What to do:\n1. Click the link.\n2. Type the size.\n\n- DK: 22 stitches\n- **Chunky**: 14\n\n3. Third")
    assert out == ("<p>What to do:</p><ol><li>Click the link.</li><li>Type the size.</li></ol>"
                   "<ul><li>DK: 22 stitches</li><li><strong>Chunky</strong>: 14</li></ul>"
                   '<ol start="3"><li>Third</li></ol>')


def test_code_blocks_stay_as_they_are():
    assert shown("Here:\n```html\n<b>**not bold**</b>\n  indented\n```\nDone") == (
        "<p>Here:</p><pre><code><b>**not bold**</b>\n  indented</code></pre><p>Done</p>")


def test_nothing_in_a_reply_becomes_markup():
    out = shown('<img src=x onerror=alert(1)> [x](javascript:alert(1)) https://ok.example/"><b>')
    # The fake page prints text as is: what matters is it's a text node, not an element.
    assert out == ('<p><img src=x onerror=alert(1)> [x](javascript:alert(1)) '
                   f'<a href="https://ok.example/"{LINK}>https://ok.example/</a>"><b></p>')
    assert "javascript:" not in re.findall(r'href="([^"]+)"', out)[0]


def test_every_reply_place_uses_it():
    source = PAGE.read_text(encoding="utf-8")
    assert source.count("window.fillReply(") == 3
    assert "escapeHtml(data.text)" not in source
