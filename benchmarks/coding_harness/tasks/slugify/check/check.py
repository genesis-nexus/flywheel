import sys
sys.path.insert(0, ".")
from textutil import slugify

cases = {
    "Hello World": "hello-world",
    "  Hello,   World!  ": "hello-world",
    "Crème Brûlée": "creme-brulee",
    "Ünïcödé façade": "unicode-facade",
    "a--b__c": "a-b-c",
    "!!!": "",
    "": "",
    "Python 3.12 released": "python-3-12-released",
    "-x-": "x",
    "a\u2014b": "a-b",
    "caf\u00e9 \u2014 cr\u00e8me": "cafe-creme",
    "\u2603snow\u2603": "snow",
}
for text, want in cases.items():
    got = slugify(text)
    assert got == want, "slugify(%r) = %r, want %r" % (text, got, want)
assert slugify("hello world again", max_length=11) == "hello-world"
assert slugify("hello world again", max_length=12) == "hello-world"
assert slugify("hello world", max_length=100) == "hello-world"
assert slugify("abcdef", max_length=3) == "abc"
assert slugify("ab cd", max_length=3) == "ab"
print("slugify: ok")
