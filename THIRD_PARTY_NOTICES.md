# Third-party notices

This repository contains original code released under the MIT License (see `LICENSE`),
plus third-party components that remain under their own licenses. The MIT License
does not override the licenses of these components.

## Ketcher and Indigo

The offline molecular editor bundle in `scripts/static/ketcher/` is built from
[Ketcher](https://github.com/epam/ketcher) and
[Indigo](https://github.com/epam/indigo).

- Ketcher — Copyright (C) 2018 EPAM Systems — Apache License, Version 2.0
- Indigo — Apache License, Version 2.0

License texts and the upstream NOTICE file are included:

- `licenses/Ketcher-LICENSE.txt`
- `licenses/Ketcher-NOTICE.txt`
- `licenses/Indigo-LICENSE.txt`

The upstream Ketcher NOTICE lists dependencies under several other licenses
(BSD, MIT, MPL, LGPL, and others); see `licenses/Ketcher-NOTICE.txt` for the full notice.

## DECIMER

Recognition uses [DECIMER Image Transformer](https://github.com/Kohulan/DECIMER-Image_Transformer)
(MIT License). DECIMER and its TensorFlow dependencies are installed from PyPI by
the setup scripts; they are not bundled in this repository. Model weights are downloaded
from the public Zenodo record referenced by `scripts/download_models.py` and are not
redistributed here.

## MolScribe

The source tree at `molscribe_trial/MolScribe-main/` is
[MolScribe](https://github.com/thomas0809/MolScribe) by Yujie Qian, used as a second
recognition engine under the MIT License (Copyright (c) 2022 Yujie Qian). The full
license text is in `licenses/MolScribe-LICENSE.txt`. MolScribe's model weights
(`swin_base_char_aux_1m.pth`, downloaded during setup) and its PyTorch dependencies
are not redistributed in this repository.

MolScribe's source tree includes prebuilt Indigo libraries under
`molscribe_trial/MolScribe-main/molscribe/indigo/lib/`, distributed under the
Apache License, Version 2.0; see `licenses/Indigo-LICENSE.txt`.

Minimal compatibility shims for running MolScribe on newer Python versions live in
`molscribe_trial/shims/`:

- `shims/onmt/` contains small stubs and code derived from
  [OpenNMT-py](https://github.com/OpenNMT/OpenNMT-py) (MIT License,
  Copyright (c) 2017-Present OpenNMT); full license:
  `licenses/OpenNMT-py-LICENSE.txt`.
- `shims/SmilesPE/` contains a minimal tokenizer shim based on
  [SmilesPE](https://github.com/XinhaoLi74/SmilesPE) (Apache License, Version 2.0,
  Copyright Xinhao Li); full license: `licenses/SmilesPE-LICENSE.txt`.

## RDKit

RDKit is used for molecule parsing, canonicalization, property calculation, and
rendering. It is distributed under the BSD 3-Clause License:
<https://github.com/rdkit/rdkit/blob/master/license.txt>.

## ChemDraw (optional, not bundled)

The "复制到 PPT" (copy to PowerPoint) and "用 ChemDraw 打开" (open in ChemDraw)
features can interact with a locally installed ChemDraw application on Windows via
`scripts/copy_to_ppt.ps1` and the operating system's file association. ChemDraw is
commercial software from Revvity Signals Software and is **not** included in this
repository or its release archives. Users need their own valid ChemDraw installation
and license to use those features. No ChemDraw binaries, license keys, or other
proprietary files are redistributed here.

## Other dependencies

Dependencies listed in `requirements.txt` (Flask, TensorFlow, RapidOCR, Pillow,
OpenCV, NumPy, pywebview, and transitive dependencies) are installed from PyPI and
remain under their respective licenses. `pywebview` is distributed under the BSD
3-Clause License; Tkinter (used for the Windows setup wizard) is part of Python under
the Python Software Foundation License. Refer to each project's distribution for the
full text.
