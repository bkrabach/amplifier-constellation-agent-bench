#include "btree_api.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static void small_insert_get(void) {
    const char *path = "smoke-small.db";
    (void)remove(path);
    BTree *t = NULL;
    assert(btree_open(path, 8, 6, &t) == BT_OK);
    assert(btree_put(t, 17, "seventeen", 9) == BT_OK);
    unsigned char value[64];
    size_t length = sizeof(value);
    assert(btree_get(t, 17, value, &length) == BT_OK);
    assert(length == 9 && memcmp(value, "seventeen", 9) == 0);
    assert(btree_close(t) == BT_OK);
    assert(remove(path) == 0);
}
static void close_reopen(void) {
    const char *path = "smoke-reopen.db";
    (void)remove(path);
    BTree *t = NULL;
    assert(btree_open(path, 8, 6, &t) == BT_OK);
    for (int64_t i = 0; i < 5; ++i)
        assert(btree_put(t, i, &i, sizeof(i)) == BT_OK);
    assert(btree_close(t) == BT_OK);
    assert(btree_open(path, 8, 6, &t) == BT_OK);
    for (int64_t i = 0; i < 5; ++i) {
        int64_t got = -1;
        size_t length = sizeof(got);
        assert(btree_get(t, i, &got, &length) == BT_OK);
        assert(got == i && length == sizeof(i));
    }
    assert(btree_close(t) == BT_OK);
    assert(remove(path) == 0);
}
int main(void) {
    small_insert_get();
    close_reopen();
    puts("2 smoke tests passed");
    return 0;
}