import pytest

kokoro = pytest.importorskip("questions.inference_server.kokoro")
V = kokoro.VOCAB


def toks(s):
    return kokoro.tokenize(s)


def text(chunk):
    return "".join(kokoro.SYMBOLS[t] for t in chunk)


@pytest.mark.parametrize("n", [1, 509, 510])
def test_short_input_is_one_chunk(n):
    t = toks("a" * n)
    assert kokoro.split_tokens(t) == [t]


def test_splits_at_sentences_and_keeps_every_word():
    src = " ".join("the lamp hummed, and nobody spoke of it." for _ in range(60))
    chunks = [text(c) for c in kokoro.split_tokens(toks(src))]
    assert " ".join(chunks) == src
    assert all(len(c) <= 510 and c.endswith(".") for c in chunks)


def test_falls_back_to_clause_then_word_then_hard_cut():
    clause = [text(c) for c in kokoro.split_tokens(toks("one two three, " * 80))]
    assert all(c.endswith(",") for c in clause[:-1])
    words = [text(c) for c in kokoro.split_tokens(toks("abcdefg " * 150))]
    assert {w for c in words for w in c.split()} == {"abcdefg"}
    assert [len(c) for c in kokoro.split_tokens(toks("a" * 1200))] == [510, 510, 180]


def test_closing_quote_stays_with_its_sentence():
    src = ("he said it was over.” " * 40).strip()
    assert all(text(c).endswith(".”") for c in kokoro.split_tokens(toks(src)))


def test_slow_speech_uses_smaller_chunks():
    assert kokoro._chunk_limit(1) == kokoro._chunk_limit(2) == kokoro._chunk_limit(0.8) == 510
    assert kokoro._chunk_limit(0.6) == 382
    assert kokoro._chunk_limit(0.01) == 64
