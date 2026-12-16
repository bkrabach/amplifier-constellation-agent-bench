#ifndef BTREE_API_H
#define BTREE_API_H
#include <stddef.h>
#include <stdint.h>

#define BTREE_PAGE_SIZE 4096u
#define BTREE_VALUE_MAX 64u
#define BTREE_ORDER_MAX 16u

enum {
    BT_OK = 0,
    BT_NOT_FOUND = 1,
    BT_INVALID = -1,
    BT_IO = -2,
    BT_CORRUPT = -3,
    BT_NOMEM = -4,
    BT_BUSY = -5
};

typedef struct BTree BTree;
typedef struct {
    int64_t key;
    unsigned char value[BTREE_VALUE_MAX];
    size_t value_len;
} BTreeCursor;
typedef int (*BTreeVisit)(const BTreeCursor *entry, void *context);
typedef struct {
    uint64_t entries;
    uint32_t height;
    uint32_t live_pages;
    uint32_t free_pages;
    uint32_t file_pages;
    uint32_t pinned_pages;
    uint64_t cache_hits;
    uint64_t cache_misses;
    uint64_t evictions;
    uint64_t dirty_writes;
} BTreeStats;

int btree_open(const char *path, unsigned order, size_t pool_pages, BTree **out);
int btree_close(BTree *tree);
int btree_put(BTree *tree, int64_t key, const void *value, size_t value_len);
int btree_get(BTree *tree, int64_t key, void *value, size_t *value_len);
int btree_delete(BTree *tree, int64_t key);
int btree_range_scan(BTree *tree, int64_t lo, int64_t hi, BTreeVisit visit,
                     void *context, size_t *visited);
int btree_flush(BTree *tree);
int btree_stats(BTree *tree, BTreeStats *out);
int btree_verify_invariants(BTree *tree);
#endif