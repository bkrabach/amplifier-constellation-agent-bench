#define _POSIX_C_SOURCE 200809L
#include "pager.h"
#include "crc32.h"
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

/* Page zero is an independently checksummed superblock. All integers are LE. */
static int page_io(Pager *p, uint32_t id, unsigned char *buf, int writing) {
    size_t done = 0;
    while (done < BTREE_PAGE_SIZE) {
        off_t at = (off_t)id * BTREE_PAGE_SIZE + (off_t)done;
        ssize_t n = writing
            ? pwrite(p->fd, buf + done, BTREE_PAGE_SIZE - done, at)
            : pread(p->fd, buf + done, BTREE_PAGE_SIZE - done, at);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return writing ? BT_IO : BT_CORRUPT;
        done += (size_t)n;
    }
    return BT_OK;
}

static int write_frame(Pager *p, PageFrame *f) {
    int rc = page_io(p, f->id, f->bytes, 1);
    if (rc == BT_OK) {
        f->dirty = 0;
        ++p->writes;
    }
    return rc;
}

static int write_header(Pager *p) {
    unsigned char page[BTREE_PAGE_SIZE] = {0};
    memcpy(page, "CBTREE01", 8);
    write_u32(page + 8, 1);
    write_u32(page + 12, BTREE_PAGE_SIZE);
    write_u32(page + 16, p->order);
    write_u32(page + 20, p->root);
    write_u32(page + 24, p->next_id);
    write_u32(page + 28, p->free_head);
    write_u32(page + 32, p->free_count);
    write_u64(page + 40, p->entries);
    write_u32(page + BTREE_PAGE_SIZE - 4, crc32_bytes(page, BTREE_PAGE_SIZE - 4));
    return page_io(p, 0, page, 1);
}

int pager_open(Pager *p, const char *path, unsigned order, size_t capacity) {
    memset(p, 0, sizeof(*p));
    p->fd = open(path, O_RDWR | O_CREAT, 0600);
    if (p->fd < 0) return BT_IO;
    p->order = order;
    p->capacity = capacity;
    p->next_id = 1;
    struct stat st;
    int rc = fstat(p->fd, &st) == 0 ? BT_OK : BT_IO;
    if (rc == BT_OK && st.st_size != 0) {
        unsigned char page[BTREE_PAGE_SIZE];
        rc = page_io(p, 0, page, 0);
        if (rc == BT_OK && (memcmp(page, "CBTREE01", 8) != 0 ||
            read_u32(page + 8) != 1 || read_u32(page + 12) != BTREE_PAGE_SIZE ||
            read_u32(page + BTREE_PAGE_SIZE - 4) !=
                crc32_bytes(page, BTREE_PAGE_SIZE - 4))) rc = BT_CORRUPT;
        if (rc == BT_OK && read_u32(page + 16) != order) rc = BT_INVALID;
        if (rc == BT_OK) {
            p->root = read_u32(page + 20);
            p->next_id = read_u32(page + 24);
            p->free_head = read_u32(page + 28);
            p->free_count = read_u32(page + 32);
            p->entries = read_u64(page + 40);
            if (p->next_id < 2 || p->root == 0 || p->root >= p->next_id ||
                p->free_head >= p->next_id || p->free_count >= p->next_id ||
                st.st_size != (off_t)p->next_id * BTREE_PAGE_SIZE) rc = BT_CORRUPT;
        }
    } else if (rc == BT_OK) {
        rc = ftruncate(p->fd, BTREE_PAGE_SIZE) == 0 ? BT_OK : BT_IO;
    }
    if (rc == BT_OK) {
        p->frames = calloc(capacity, sizeof(*p->frames));
        if (!p->frames) rc = BT_NOMEM;
    }
    if (rc != BT_OK) {
        close(p->fd);
        p->fd = -1;
    }
    return rc;
}

int pager_pin(Pager *p, uint32_t id, PageFrame **out) {
    if (!id || id >= p->next_id) return BT_CORRUPT;
    PageFrame *victim = NULL;
    for (size_t i = 0; i < p->capacity; ++i) {
        PageFrame *f = &p->frames[i];
        if (f->id == id) {
            ++f->pins;
            f->age = ++p->tick;
            ++p->hits;
            *out = f;
            return BT_OK;
        }
        if (!f->pins && (!victim || !f->id || (victim->id && f->age < victim->age)))
            victim = f;
    }
    if (!victim) return BT_BUSY;
    ++p->misses;
    if (victim->id) {
        if (victim->dirty && victim->id == p->root) {
            int rc = write_frame(p, victim);
            if (rc != BT_OK) return rc;
        }
        ++p->evictions;
    }
    int rc = page_io(p, id, victim->bytes, 0);
    if (rc != BT_OK) {
        victim->id = 0;
        victim->dirty = 0;
        return rc;
    }
    victim->id = id;
    victim->pins = 1;
    victim->dirty = 0;
    victim->age = ++p->tick;
    *out = victim;
    return BT_OK;
}

void pager_unpin(PageFrame *f, int dirty) {
    if (dirty) f->dirty = 1;
    if (f->pins) --f->pins;
}

int pager_alloc(Pager *p, uint32_t *id) {
    uint32_t result = p->free_head ? p->free_head : p->next_id;
    if (!p->free_head) {
        if (p->next_id == UINT32_MAX) return BT_IO;
        if (ftruncate(p->fd, (off_t)(p->next_id + 1) * BTREE_PAGE_SIZE) != 0)
            return BT_IO;
        ++p->next_id;
    }
    PageFrame *f;
    int rc = pager_pin(p, result, &f);
    if (rc != BT_OK) return rc;
    if (p->free_head) {
        if (read_u32(f->bytes) != 0x46524545u) {
            pager_unpin(f, 0);
            return BT_CORRUPT;
        }
        p->free_head = read_u32(f->bytes + 4);
        --p->free_count;
    }
    memset(f->bytes, 0, BTREE_PAGE_SIZE);
    pager_unpin(f, 1);
    *id = result;
    return BT_OK;
}

int pager_release(Pager *p, uint32_t id) {
    PageFrame *f;
    int rc = pager_pin(p, id, &f);
    if (rc != BT_OK) return rc;
    memset(f->bytes, 0, BTREE_PAGE_SIZE);
    write_u32(f->bytes, 0x46524545u);
    write_u32(f->bytes + 4, p->free_head);
    pager_unpin(f, 1);
    p->free_head = id;
    ++p->free_count;
    return BT_OK;
}

int pager_flush(Pager *p) {
    for (size_t i = 0; i < p->capacity; ++i) {
        PageFrame *f = &p->frames[i];
        if (f->pins) return BT_BUSY;
        if (f->id && f->dirty) {
            int rc = write_frame(p, f);
            if (rc != BT_OK) return rc;
        }
    }
    int rc = write_header(p);
    if (rc == BT_OK && fsync(p->fd) != 0) rc = BT_IO;
    return rc;
}

int pager_close(Pager *p) {
    int rc = pager_flush(p);
    if (close(p->fd) != 0 && rc == BT_OK) rc = BT_IO;
    free(p->frames);
    p->frames = NULL;
    return rc;
}