# Rosehip

A music player designed for convenient management of a large music library.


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