# Rosehip

A music player designed for convenient management of a large music library.

<p align="center"><img src="/img/screenshot.png?raw=true" alt="Rosehip" width="743"></p>


## Features

- Optimized for handling a vast number of tracks without latency or excessive RAM usage
- Support for various formats: MP3, OGG, FLAC, Wavpack, tracker modules, and others
- Support for CUE sheets in various encodings for different types of files
- Convenient search with tag-based filtering and the ability to search in other languages without needing to switch your keyboard layout (including Russian, CJK, Arabic, and others)


## Requirements

- Python ≥3.14
- libcue
- FFmpeg
- Other dependencies from requirements.txt


## Building and running

```shell
git clone https://github.com/xxkfqz/rosehip.git
cd rosehip/librosehip
make
cd ..
ln -s ./librosehip/librosehip.so librosehip.so
python -m venv .venv
./.venv/bin/pip install -r ./requirements.txt
# Running
./.venv/bin/python ./main.py
```
