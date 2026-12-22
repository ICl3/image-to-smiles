# -*- coding: utf-8 -*-
"""MolScribe 推理最小依赖补丁：只保留 get_transforms(augment=False) 需要的 CropWhite。

官方 augment.py 依赖 albumentations 1.1 的私有函数（训练增强用），而本机装的是新版
albumentations，导入私有函数会失败。推理路径只需要 CropWhite，这里原样复制。
"""
import cv2
import numpy as np
import albumentations as A


class CropWhite(A.DualTransform):
    def __init__(self, value=(255, 255, 255), pad=0, p=1.0):
        super(CropWhite, self).__init__(p=p)
        self.value = value
        self.pad = pad
        assert pad >= 0

    def update_params(self, params, **kwargs):
        super().update_params(params, **kwargs)
        assert "image" in kwargs
        img = kwargs["image"]
        height, width, _ = img.shape
        x = (img != self.value).sum(axis=2)
        if x.sum() == 0:
            return params
        row_sum = x.sum(axis=1)
        top = 0
        while row_sum[top] == 0 and top + 1 < height:
            top += 1
        bottom = height
        while row_sum[bottom - 1] == 0 and bottom - 1 > top:
            bottom -= 1
        col_sum = x.sum(axis=0)
        left = 0
        while col_sum[left] == 0 and left + 1 < width:
            left += 1
        right = width
        while col_sum[right - 1] == 0 and right - 1 > left:
            right -= 1
        params.update({"crop_top": top, "crop_bottom": height - bottom,
                       "crop_left": left, "crop_right": width - right})
        return params

    def apply(self, img, crop_top=0, crop_bottom=0, crop_left=0, crop_right=0, **params):
        h, w = img.shape[:2]
        return img[crop_top:h - crop_bottom, crop_left:w - crop_right]

    def apply_to_keypoint(self, keypoint, crop_top=0, crop_bottom=0,
                          crop_left=0, crop_right=0, **params):
        x, y, angle, scale = keypoint[:4]
        return x - crop_left, y - crop_top, angle, scale

    # albumentations 2.x 要求实现复数形式的钩子（推理时 keypoints=[]，实际不会用到）
    def apply_to_keypoints(self, keypoints, crop_top=0, crop_bottom=0,
                           crop_left=0, crop_right=0, **params):
        out = []
        for kp in keypoints:
            kp = list(kp)
            kp[0] -= crop_left
            kp[1] -= crop_top
            out.append(tuple(kp))
        return out

    def apply_to_mask(self, mask, crop_top=0, crop_bottom=0, crop_left=0, crop_right=0, **params):
        h, w = mask.shape[:2]
        return mask[crop_top:h - crop_bottom, crop_left:w - crop_right]

    def get_transform_init_args_names(self):
        return ("value", "pad")
