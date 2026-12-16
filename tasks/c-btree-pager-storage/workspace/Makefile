CC = gcc
CFLAGS = -std=c11 -O1 -g -Wall -Wextra -Werror -fsanitize=address,undefined -fno-omit-frame-pointer -fno-pie
LDFLAGS = -fsanitize=address,undefined -no-pie
SOURCES = $(wildcard src/*.c)

.PHONY: test clean
test: smoke
	ASAN_OPTIONS=detect_leaks=0:halt_on_error=1 UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1 ./smoke

smoke: $(SOURCES) $(wildcard src/*.h) test_smoke.c
	$(CC) $(CFLAGS) -Isrc $(SOURCES) test_smoke.c $(LDFLAGS) -o $@

clean:
	rm -f smoke smoke-small.db smoke-reopen.db