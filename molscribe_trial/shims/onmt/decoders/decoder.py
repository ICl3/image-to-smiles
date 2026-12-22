import torch.nn as nn


class DecoderBase(nn.Module):
    """minimal stub: MolScribe imports it but only uses its own TransformerDecoderBase"""
    def __init__(self, attentional=True, *args, **kwargs):
        super().__init__()
        self.attentional = attentional
