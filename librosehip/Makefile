TARGET   := librosehip.so

CC       ?= gcc
CFLAGS   := -O2 -march=native -flto -std=c23 -Wall -Wextra -fPIC -D_REENTRANT -fno-strict-aliasing -fno-strict-overflow
LDFLAGS  := -lm -lpipewire-0.3 -lavcodec -lavformat -lavutil -pthread -shared -Wl,-soname,$(TARGET)
INCLUDES := -I/usr/include/pipewire-0.3 -I/usr/include/spa-0.2

SRCS     := $(wildcard *.c)
OBJS     := $(SRCS:.c=.o)
DEPS     := $(OBJS:.o=.d)

.PHONY: all clean install

all: $(TARGET)

$(TARGET): $(OBJS)
	$(CC) $(LDFLAGS) -o $@ $^

%.o: %.c
	$(CC) $(CFLAGS) $(INCLUDES) -c $< -o $@

clean:
	rm -f $(OBJS) $(TARGET)
