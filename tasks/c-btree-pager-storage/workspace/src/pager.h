#ifndef PAGER_H
#define PAGER_H
#include "btree_api.h"

typedef struct {
    uint32_t id;
    unsigned pins;
    int dirty;
    uint64_t age;
    unsigned char bytes[BTREE_PAGE_SIZE];
} PageFrame;
typedef struct {
    int fd;
    unsigned order;
    uint32_t root, next_id, free_head, free_count;
    uint64_t entries, tick, hits, misses, evictions, writes;
    size_t capacity;
    PageFrame *frames;
} Pager;

int pager_open(Pager *p, const char *path, unsigned order, size_t capacity);
int pager_pin(Pager *p, uint32_t id, PageFrame **out);
void pager_unpin(PageFrame *frame, int dirty);
int pager_alloc(Pager *p, uint32_t *id);
int pager_release(Pager *p, uint32_t id);
int pager_flush(Pager *p);
int pager_close(Pager *p);
#endif