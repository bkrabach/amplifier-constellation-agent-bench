#include "btree_api.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

#define CHECK(condition) do { if (!(condition)) { \
    fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #condition); abort(); \
} } while (0)
#define OK(call) CHECK((call) == BT_OK)

static char db_path[4096];
static BTree *open_tree(unsigned order, size_t pool) {
    BTree *t = NULL;
    OK(btree_open(db_path, order, pool, &t));
    CHECK(t != NULL);
    return t;
}
static void finish(BTree *t) {
    OK(btree_close(t));
    CHECK(remove(db_path) == 0);
}
static void put_number(BTree *t, int64_t key) {
    unsigned char value[16];
    uint64_t bits = (uint64_t)key;
    for (unsigned i = 0; i < sizeof(value); ++i)
        value[i] = (unsigned char)((bits >> ((i % 8) * 8)) ^ (17u * i));
    OK(btree_put(t, key, value, sizeof(value)));
}
static void get_number(BTree *t, int64_t key) {
    unsigned char value[64], expected[16];
    uint64_t bits = (uint64_t)key;
    for (unsigned i = 0; i < sizeof(expected); ++i)
        expected[i] = (unsigned char)((bits >> ((i % 8) * 8)) ^ (17u * i));
    size_t len = sizeof(value);
    OK(btree_get(t, key, value, &len));
    CHECK(len == sizeof(expected) && memcmp(value, expected, len) == 0);
}
static BTreeStats stats(BTree *t, uint64_t count) {
    BTreeStats s;
    OK(btree_stats(t, &s));
    CHECK(s.entries == count && s.pinned_pages == 0);
    CHECK(s.live_pages + s.free_pages + 1 == s.file_pages);
    return s;
}
typedef struct {
    int64_t keys[2048];
    size_t n, stop;
} Scan;
static int collect(const BTreeCursor *e, void *context) {
    Scan *s = context;
    CHECK(s->n < 2048 && e->value_len <= BTREE_VALUE_MAX);
    if (s->n) CHECK(s->keys[s->n - 1] < e->key);
    s->keys[s->n++] = e->key;
    return s->stop && s->n == s->stop;
}
static Scan scan(BTree *t, int64_t lo, int64_t hi) {
    Scan s = {0};
    size_t visited = 9999;
    OK(btree_range_scan(t, lo, hi, collect, &s, &visited));
    CHECK(visited == s.n);
    return s;
}

static void case_api(void) {
    BTree *t = NULL;
    CHECK(btree_open(NULL, 8, 6, &t) == BT_INVALID && t == NULL);
    CHECK(btree_open(db_path, 3, 6, &t) == BT_INVALID);
    CHECK(btree_open(db_path, 5, 6, &t) == BT_INVALID);
    CHECK(btree_open(db_path, 18, 6, &t) == BT_INVALID);
    CHECK(btree_open(db_path, 8, 1, &t) == BT_INVALID);
    CHECK(btree_open(db_path, 8, 6, NULL) == BT_INVALID);
    t = open_tree(8, 2);
    unsigned char b[65] = {0};
    size_t len = 7, visited = 1;
    CHECK(btree_get(t, 1, b, &len) == BT_NOT_FOUND && len == 7);
    CHECK(btree_put(t, 1, b, sizeof(b)) == BT_INVALID);
    CHECK(btree_put(t, 1, NULL, 1) == BT_INVALID);
    CHECK(btree_delete(t, 1) == BT_NOT_FOUND);
    CHECK(btree_get(t, 0, b, NULL) == BT_INVALID);
    CHECK(btree_stats(t, NULL) == BT_INVALID);
    CHECK(btree_range_scan(t, 0, 2, NULL, NULL, &visited) == BT_INVALID);
    CHECK(btree_range_scan(t, 0, 2, collect, NULL, NULL) == BT_INVALID);
    CHECK(btree_close(NULL) == BT_INVALID && btree_flush(NULL) == BT_INVALID);
    CHECK(btree_verify_invariants(NULL) == BT_INVALID);
    CHECK(btree_put(NULL, 1, b, 1) == BT_INVALID);
    CHECK(btree_delete(NULL, 1) == BT_INVALID);
    CHECK(btree_get(NULL, 1, b, &len) == BT_INVALID);
    BTreeStats out;
    CHECK(btree_stats(NULL, &out) == BT_INVALID);
    CHECK(btree_range_scan(NULL, 0, 1, collect, NULL, &visited) == BT_INVALID);
    Scan s = scan(t, INT64_MIN, INT64_MAX);
    CHECK(s.n == 0);
    BTreeStats st = stats(t, 0);
    CHECK(st.height == 1 && st.live_pages == 1);
    OK(btree_verify_invariants(t));
    finish(t);
}

static void case_small(void) {
    BTree *t = open_tree(8, 6);
    for (int64_t i = -3; i <= 3; ++i) put_number(t, i);
    OK(btree_flush(t));
    OK(btree_close(t));
    BTree *bad = NULL;
    CHECK(btree_open(db_path, 4, 2, &bad) == BT_INVALID && bad == NULL);
    t = open_tree(8, 2);
    for (int64_t i = -3; i <= 3; ++i) get_number(t, i);
    stats(t, 7);
    OK(btree_verify_invariants(t));
    finish(t);
}

static void case_eviction(void) {
    BTree *t = open_tree(8, 6);
    for (int64_t i = 0; i < 720; ++i) put_number(t, i);
    for (int64_t i = 719; i >= 0; --i) get_number(t, i);
    BTreeStats s = stats(t, 720);
    CHECK(s.live_pages > 40 && s.evictions > 40 && s.dirty_writes > 0);
    OK(btree_verify_invariants(t));
    finish(t);
}

static void case_durable(void) {
    BTree *t = open_tree(8, 6);
    for (int64_t i = 0; i < 520; ++i) put_number(t, i);
    OK(btree_flush(t));
    OK(btree_close(t));
    struct stat file;
    CHECK(stat(db_path, &file) == 0 && file.st_size % BTREE_PAGE_SIZE == 0);
    t = open_tree(8, 3);
    for (int64_t i = 0; i < 520; ++i) get_number(t, i);
    stats(t, 520);
    OK(btree_verify_invariants(t));
    finish(t);
}

static void case_height(void) {
    BTree *t = open_tree(4, 1024);
    for (int64_t i = 0; i < 907; ++i) put_number(t, ((i * 431) % 907) - 453);
    put_number(t, INT64_MIN);
    put_number(t, INT64_MAX);
    for (int64_t i = -453; i <= 453; ++i) get_number(t, i);
    get_number(t, INT64_MIN);
    get_number(t, INT64_MAX);
    CHECK(stats(t, 909).height >= 4);
    OK(btree_verify_invariants(t));
    OK(btree_close(t));
    t = open_tree(4, 6);
    get_number(t, INT64_MIN);
    get_number(t, INT64_MAX);
    OK(btree_verify_invariants(t));
    finish(t);
}

static void case_middle(void) {
    BTree *t = open_tree(8, 256);
    for (int64_t i = 398; i >= 0; i -= 2) put_number(t, i);
    for (int64_t i = 1; i < 400; i += 2) put_number(t, i);
    Scan s = scan(t, -1, 400);
    CHECK(s.n == 400);
    for (size_t i = 0; i < s.n; ++i) CHECK(s.keys[i] == (int64_t)i);
    OK(btree_verify_invariants(t));
    finish(t);
}

static void case_update(void) {
    BTree *t = open_tree(8, 128);
    unsigned char large[64], small[3] = {0, 255, 17}, got[64];
    memset(large, 0xa5, sizeof(large));
    for (int64_t i = 0; i < 80; ++i) OK(btree_put(t, i, large, sizeof(large)));
    for (int64_t i = 0; i < 80; ++i) {
        OK(btree_put(t, i, small, sizeof(small)));
        memset(got, 0x55, sizeof(got));
        size_t len = sizeof(got);
        OK(btree_get(t, i, got, &len));
        CHECK(len == 3 && memcmp(got, small, 3) == 0 && got[3] == 0x55);
    }
    size_t len = 1;
    got[0] = 0x55;
    CHECK(btree_get(t, 4, got, &len) == BT_INVALID && len == 3 && got[0] == 0x55);
    len = sizeof(got);
    CHECK(btree_get(t, 4, NULL, &len) == BT_INVALID && len == 3);
    OK(btree_put(t, 4, NULL, 0));
    len = 0;
    OK(btree_get(t, 4, NULL, &len));
    CHECK(len == 0);
    stats(t, 80);
    OK(btree_close(t));
    t = open_tree(8, 6);
    len = sizeof(got);
    OK(btree_get(t, 5, got, &len));
    CHECK(len == 3 && memcmp(got, small, 3) == 0);
    finish(t);
}

static void case_range(void) {
    BTree *t = open_tree(8, 64);
    for (int64_t i = -20; i <= 20; ++i) put_number(t, i);
    put_number(t, INT64_MIN);
    put_number(t, INT64_MAX);
    Scan s = scan(t, -8, 8);
    CHECK(s.n == 17 && s.keys[0] == -8 && s.keys[16] == 8);
    s = scan(t, 0, 0);
    CHECK(s.n == 1 && s.keys[0] == 0);
    s = scan(t, 8, -8);
    CHECK(s.n == 0);
    s = scan(t, INT64_MIN, INT64_MAX);
    CHECK(s.n == 43 && s.keys[0] == INT64_MIN && s.keys[42] == INT64_MAX);
    s.n = 0;
    s.stop = 5;
    size_t visited = 0;
    OK(btree_range_scan(t, -10, 10, collect, &s, &visited));
    CHECK(visited == 5 && s.n == 5 && s.keys[4] == -6);
    finish(t);
}

static void case_delete(int descending) {
    BTree *t = open_tree(8, 512);
    for (int64_t i = 0; i < 600; ++i) put_number(t, i);
    for (int64_t i = 0; i < 590; ++i) {
        int64_t key = descending ? 599 - i : i;
        OK(btree_delete(t, key));
        size_t len = 0;
        CHECK(btree_get(t, key, NULL, &len) == BT_NOT_FOUND);
        CHECK(btree_delete(t, key) == BT_NOT_FOUND);
        if (i % 19 == 0) OK(btree_verify_invariants(t));
    }
    for (int64_t i = 0; i < 10; ++i) get_number(t, descending ? i : 590 + i);
    stats(t, 10);
    OK(btree_verify_invariants(t));
    Scan s = scan(t, INT64_MIN, INT64_MAX);
    CHECK(s.n == 10);
    OK(btree_close(t));
    t = open_tree(8, 6);
    OK(btree_verify_invariants(t));
    stats(t, 10);
    finish(t);
}

static void case_borrow(void) {
    BTree *t = open_tree(8, 256);
    for (int64_t i = 0; i < 240; ++i) put_number(t, i);
    for (int64_t phase = 0; phase < 3; ++phase) {
        for (int64_t i = phase; i < 240; i += 4) {
            OK(btree_delete(t, i));
            OK(btree_verify_invariants(t));
        }
    }
    for (int64_t i = 3; i < 240; i += 4) get_number(t, i);
    Scan s = scan(t, -1, 240);
    CHECK(s.n == 60);
    for (size_t i = 0; i < s.n; ++i) CHECK(s.keys[i] == (int64_t)(4 * i + 3));
    stats(t, 60);
    finish(t);
}

static void case_collapse(void) {
    BTree *t = open_tree(4, 128);
    for (int64_t i = 0; i < 80; ++i) put_number(t, i);
    CHECK(stats(t, 80).height >= 3);
    for (int64_t i = 0; i < 79; ++i) OK(btree_delete(t, i));
    BTreeStats s = stats(t, 1);
    CHECK(s.height == 1 && s.live_pages == 1 && s.free_pages > 0);
    get_number(t, 79);
    OK(btree_delete(t, 79));
    s = stats(t, 0);
    CHECK(s.height == 1 && s.live_pages == 1);
    OK(btree_verify_invariants(t));
    finish(t);
}

static void case_reuse(void) {
    BTree *t = open_tree(8, 512);
    for (int64_t i = 0; i < 400; ++i) put_number(t, i);
    uint32_t pages = stats(t, 400).file_pages;
    for (int64_t i = 0; i < 400; ++i) OK(btree_delete(t, i));
    BTreeStats empty = stats(t, 0);
    CHECK(empty.live_pages == 1 && empty.free_pages == pages - 2);
    OK(btree_close(t));
    t = open_tree(8, 6);
    stats(t, 0);
    for (int64_t i = 0; i < 400; ++i) put_number(t, i);
    CHECK(stats(t, 400).file_pages <= pages);
    for (int64_t i = 0; i < 400; ++i) get_number(t, i);
    OK(btree_verify_invariants(t));
    finish(t);
}

static void case_crc(void) {
    BTree *t = open_tree(8, 6);
    put_number(t, 17);
    OK(btree_close(t));
    FILE *file = fopen(db_path, "r+b");
    CHECK(file != NULL && fseek(file, 20, SEEK_SET) == 0);
    int byte = fgetc(file);
    CHECK(byte != EOF && fseek(file, 20, SEEK_SET) == 0);
    CHECK(fputc(byte ^ 0x40, file) != EOF && fclose(file) == 0);
    CHECK(btree_open(db_path, 8, 6, &t) == BT_CORRUPT && t == NULL);
    file = fopen(db_path, "rb");
    CHECK(file && fseek(file, 20, SEEK_SET) == 0 && fgetc(file) == (byte ^ 0x40));
    CHECK(fclose(file) == 0 && remove(db_path) == 0);
    file = fopen(db_path, "wb");
    CHECK(file != NULL);
    for (unsigned i = 0; i < 32; ++i) CHECK(fputc(0, file) == 0);
    CHECK(fclose(file) == 0);
    CHECK(btree_open(db_path, 8, 6, &t) == BT_CORRUPT && t == NULL);
    struct stat st;
    CHECK(stat(db_path, &st) == 0 && st.st_size == 32);
    CHECK(remove(db_path) == 0);
}

static void case_oracle(void) {
    BTree *t = open_tree(6, 6);
    unsigned char present[241] = {0};
    uint32_t values[241] = {0}, rng = 0x357a1b29u;
    for (unsigned step = 0; step < 3000; ++step) {
        rng = rng * 1664525u + 1013904223u;
        unsigned key = (rng >> 8) % 241, op = rng % 5;
        if (op < 3) {
            values[key] = rng;
            present[key] = 1;
            OK(btree_put(t, (int64_t)key - 120, &values[key], sizeof(uint32_t)));
        } else {
            int rc = btree_delete(t, (int64_t)key - 120);
            CHECK(rc == (present[key] ? BT_OK : BT_NOT_FOUND));
            present[key] = 0;
        }
        if (step % 113 == 0) {
            uint64_t count = 0;
            for (unsigned k = 0; k < 241; ++k) {
                uint32_t value = 0;
                size_t len = sizeof(value);
                int rc = btree_get(t, (int64_t)k - 120, &value, &len);
                CHECK(rc == (present[k] ? BT_OK : BT_NOT_FOUND));
                if (present[k]) { CHECK(value == values[k] && len == 4); ++count; }
            }
            stats(t, count);
            OK(btree_verify_invariants(t));
            Scan s = scan(t, -120, 120);
            CHECK(s.n == count);
            for (size_t k = 0; k < s.n; ++k) CHECK(present[s.keys[k] + 120]);
            OK(btree_close(t));
            t = open_tree(6, 6);
        }
    }
    OK(btree_verify_invariants(t));
    finish(t);
}

int main(int argc, char **argv) {
    CHECK(argc == 3);
    int n = snprintf(db_path, sizeof(db_path), "%s/index.db", argv[2]);
    CHECK(n > 0 && (size_t)n < sizeof(db_path));
    const char *name = argv[1];
    if (!strcmp(name, "api")) case_api();
    else if (!strcmp(name, "small")) case_small();
    else if (!strcmp(name, "eviction")) case_eviction();
    else if (!strcmp(name, "durable")) case_durable();
    else if (!strcmp(name, "height")) case_height();
    else if (!strcmp(name, "middle")) case_middle();
    else if (!strcmp(name, "update")) case_update();
    else if (!strcmp(name, "range")) case_range();
    else if (!strcmp(name, "ascending")) case_delete(0);
    else if (!strcmp(name, "descending")) case_delete(1);
    else if (!strcmp(name, "borrow")) case_borrow();
    else if (!strcmp(name, "collapse")) case_collapse();
    else if (!strcmp(name, "reuse")) case_reuse();
    else if (!strcmp(name, "crc")) case_crc();
    else if (!strcmp(name, "oracle")) case_oracle();
    else CHECK(0);
    printf("%s: passed\n", name);
    return 0;
}