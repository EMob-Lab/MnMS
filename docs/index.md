# Welcome to MnMS's technical documentation!


## Description

MnMS (**M**ultimodal **N**etwork **M**odelling and **S**imulation) is a multimodal dynamic traffic simulator
designed for a large urban scale. It results from all research activities of the ERC MAGnUM project.
Further extensions related to on-demand mobility have been developed with the DIT4TraM project.


## Requirements

MnMS depends on [HiPOP](https://github.com/EMob-Lab/HiPOP), the C++ graph library used under the hood.
It is declared as a regular dependency, and is therefore fetched automatically
from [PyPI](https://pypi.org/project/HiPOP/) when necessary.
For most users this is transparent: a prebuilt HiPOP distribution adapted
to your OS / system architecture is downloaded, and no C++ toolchain is required.

For an exhaustive list of dependencies required by MnMS, please refer to the `pyproject.toml` file
at the repository root.


## Developer setup

Please refer to the `DEVELOPMENT.md` file at the repository root for how to set up
a development environment and run common development tasks.
