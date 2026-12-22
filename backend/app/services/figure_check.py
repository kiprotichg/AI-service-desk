"""Check that the figures in an ERP answer come from the ERP data.

The model sometimes copies the wrong number (a contract's total as one line's price)
or adds figures up wrongly. Every amount in an answer must either appear in what the
lookups returned, or be the result of a calculation written out in the answer
("45,000 + 3,500 = 48,500") whose numbers are known and whose result is right.
Small whole numbers (counts, days, months), years and numbers from the question are
not checked.
"""
import decimal
import re

_DATE = re.compile(r"\b\d{4}-\d{2}(?:-\d{2})?\b|\b\d{1,2}[/.]\d{1,2}[/.]\d{2,4}\b"
                   r"|\b\d{1,2}:\d{2}(?::\d{2})?\b")
_CODE = re.compile(r"\b[A-Za-z]+[-_/]?\d[\w/-]*\b|\b\d+[A-Za-z][\w-]*\b")   # SC00132, SI9001, 3rd
_NUM = r"[-−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_NUMBER = re.compile(rf"(?<![\w.,]){_NUM}(?![\w])%?")
_CALC = re.compile(rf"((?:{_NUM}%?\s*[-−+×x*/÷]\s*)+{_NUM}%?)\s*(?:=|is|equals)\s*({_NUM})%?",
                   re.I)


def _value(text):
    text = text.replace(",", "").replace("−", "-").rstrip("%").strip()
    try:
        return round(float(text), 2)
    except ValueError:
        return None


def known_figures(data, found=None):
    """Every number anywhere in the lookup results (numbers, and numbers inside text)."""
    found = set() if found is None else found

    def add(x):
        x = round(float(x), 2)
        found.update({x, abs(x)})
        if 0 < abs(x) <= 1:
            found.add(round(abs(x) * 100, 2))    # 0.4 shown as 40%

    if isinstance(data, bool) or data is None:
        return found
    if isinstance(data, (int, float, decimal.Decimal)):
        add(data)
    elif isinstance(data, str):
        for m in _NUMBER.finditer(_CODE.sub(" ", data)):
            v = _value(m.group())
            if v is not None:
                add(v)
        v = _value(data)
        if v is not None:
            add(v)
    elif isinstance(data, dict):
        for v in data.values():
            known_figures(v, found)
    elif isinstance(data, (list, tuple, set)):
        for v in data:
            known_figures(v, found)
    return found


def _checked(v):
    """Small whole numbers and years are counts and dates, not amounts."""
    whole = float(v).is_integer()
    return not (whole and (abs(v) < 100 or 1900 <= abs(v) <= 2100))


def _calc_result(expr):
    """Work out "a + b - c" (left to right, × and / first); None if it can't be read."""
    tokens = re.findall(rf"{_NUM}%?|[-−+×x*/÷]", expr, re.I)
    # A minus straight after a number is an operator, not a sign.
    values, ops = [], []
    expect_number = True
    for t in tokens:
        if expect_number:
            v = _value(t)
            if v is None:
                return None, []
            values.append(v)
            expect_number = False
        else:
            ops.append({"−": "-", "x": "*", "X": "*", "×": "*", "÷": "/"}.get(t, t))
            expect_number = True
    if len(values) != len(ops) + 1:
        return None, []
    try:
        terms, signs = [values[0]], []
        for op, v in zip(ops, values[1:]):
            if op in "*/":
                terms[-1] = terms[-1] * v if op == "*" else terms[-1] / v
            else:
                terms.append(v)
                signs.append(op)
        total = terms[0]
        for s, t in zip(signs, terms[1:]):
            total = total + t if s == "+" else total - t
    except ZeroDivisionError:
        return None, []
    return round(total, 2), values


def unknown_figures(answer, lookup_results, question=""):
    """The amounts in the answer that the ERP data doesn't back, as written in the answer."""
    known = known_figures(list(lookup_results))
    known |= {v for v in (_value(m.group()) for m in _NUMBER.finditer(_CODE.sub(" ", question or "")))
              if v is not None}
    text = _CODE.sub(" ", _DATE.sub(" ", answer or ""))
    # Written-out calculations: the result counts as known when the inputs are known and
    # the arithmetic is right (a wrong sum stays unknown and gets flagged).
    for m in _CALC.finditer(text):
        result, inputs = _calc_result(m.group(1))
        stated = _value(m.group(2))
        if (result is not None and stated is not None and abs(result - stated) <= 0.01
                and all(abs(v) in known or v in known or not _checked(v) for v in inputs)):
            known.update({stated, abs(stated)})
    out = []
    for m in _NUMBER.finditer(text):
        v = _value(m.group())
        if v is None or not _checked(v) or v in known or abs(v) in known:
            continue
        if m.group() not in out:
            out.append(m.group())
    return out
