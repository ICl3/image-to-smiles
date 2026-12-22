# -*- coding: utf-8 -*-
"""SmilesPE.pretokenizer 的最小替代（官方包依赖 gensim，Python 3.14 上无法编译）。

MolScribe 推理只用到 atomwise_tokenizer 这一个纯字符串函数，直接照抄官方实现。
"""
import re

__all__ = ["atomwise_tokenizer"]

_PATTERN = ("(\\[[^\\]]+\\]|Br?|Cl?|N|O|S|P|F|I|b|c|n|o|s|p|\\(|\\)|\\.|=|#|-|\\+|"
            "\\\\\\\\|\\/|:|~|@|\\?|>|\\*|\\$|\\%[0-9]{2}|[0-9])")
_REGEX = re.compile(_PATTERN)


def atomwise_tokenizer(smi, exclusive_tokens=None):
    tokens = _REGEX.findall(smi)
    if exclusive_tokens:
        for i, tok in enumerate(tokens):
            if tok.startswith('[') and tok not in exclusive_tokens:
                tokens[i] = '[UNK]'
    return tokens
