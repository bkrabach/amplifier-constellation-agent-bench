"""Known-good source-only overlay for the C pager task; protected files stay untouched."""

REFERENCE_FILES: dict[str, str] = {
    "src/pager.c": r'''#define _POSIX_C_SOURCE 200809L
#include "pager.h"
#include "crc32.h"
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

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
        if (victim->dirty) {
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
''',
    "src/node.c": r'''#include "node.h"
#include "crc32.h"
#include <string.h>

int node_load(Pager *p, uint32_t id, Node *n) {
    PageFrame *f;
    int rc = pager_pin(p, id, &f);
    if (rc != BT_OK) return rc;
    memset(n, 0, sizeof(*n));
    n->id = id;
    n->leaf = read_u32(f->bytes + 4);
    n->n = read_u32(f->bytes + 8);
    n->next = read_u32(f->bytes + 12);
    n->prev = read_u32(f->bytes + 16);
    if (read_u32(f->bytes) != 0x4e4f4445u || n->leaf > 1 || n->n > p->order) {
        pager_unpin(f, 0);
        return BT_CORRUPT;
    }
    size_t at = 24;
    for (unsigned i = 0; i < n->n; ++i) {
        uint64_t bits = read_u64(f->bytes + at);
        memcpy(&n->keys[i], &bits, sizeof(bits));
        at += 8;
        if (n->leaf) {
            n->lengths[i] = f->bytes[at++];
            if (n->lengths[i] > BTREE_VALUE_MAX) rc = BT_CORRUPT;
            memcpy(n->values[i], f->bytes + at, BTREE_VALUE_MAX);
            at += BTREE_VALUE_MAX;
        }
    }
    if (!n->leaf)
        for (unsigned i = 0; i <= n->n; ++i, at += 4)
            n->child[i] = read_u32(f->bytes + at);
    pager_unpin(f, 0);
    return rc;
}

int node_save(Pager *p, const Node *n) {
    if (n->n > p->order) return BT_CORRUPT;
    PageFrame *f;
    int rc = pager_pin(p, n->id, &f);
    if (rc != BT_OK) return rc;
    memset(f->bytes, 0, BTREE_PAGE_SIZE);
    write_u32(f->bytes, 0x4e4f4445u);
    write_u32(f->bytes + 4, n->leaf);
    write_u32(f->bytes + 8, n->n);
    write_u32(f->bytes + 12, n->next);
    write_u32(f->bytes + 16, n->prev);
    size_t at = 24;
    for (unsigned i = 0; i < n->n; ++i) {
        write_u64(f->bytes + at, (uint64_t)n->keys[i]);
        at += 8;
        if (n->leaf) {
            f->bytes[at++] = n->lengths[i];
            memcpy(f->bytes + at, n->values[i], BTREE_VALUE_MAX);
            at += BTREE_VALUE_MAX;
        }
    }
    if (!n->leaf)
        for (unsigned i = 0; i <= n->n; ++i, at += 4)
            write_u32(f->bytes + at, n->child[i]);
    pager_unpin(f, 1);
    return BT_OK;
}

int node_new(Pager *p, unsigned leaf, Node *n) {
    memset(n, 0, sizeof(*n));
    n->leaf = leaf;
    return pager_alloc(p, &n->id);
}
unsigned node_lower_bound(const Node *n, int64_t key) {
    unsigned lo = 0, hi = n->n;
    while (lo < hi) {
        unsigned mid = lo + (hi - lo) / 2;
        if (n->keys[mid] < key) lo = mid + 1;
        else hi = mid;
    }
    return lo;
}
unsigned node_child_index(const Node *n, int64_t key) {
    unsigned at = node_lower_bound(n, key);
    return at < n->n && n->keys[at] == key ? at + 1 : at;
}
void node_insert_value(Node *n, unsigned at, int64_t key, const void *v, size_t len) {
    for (unsigned i = n->n; i > at; --i) {
        n->keys[i] = n->keys[i - 1];
        n->lengths[i] = n->lengths[i - 1];
        memcpy(n->values[i], n->values[i - 1], BTREE_VALUE_MAX);
    }
    n->keys[at] = key;
    n->lengths[at] = (unsigned char)len;
    memset(n->values[at], 0, BTREE_VALUE_MAX);
    if (len) memcpy(n->values[at], v, len);
    ++n->n;
}
void node_remove_value(Node *n, unsigned at) {
    for (unsigned i = at; i + 1 < n->n; ++i) {
        n->keys[i] = n->keys[i + 1];
        n->lengths[i] = n->lengths[i + 1];
        memcpy(n->values[i], n->values[i + 1], BTREE_VALUE_MAX);
    }
    --n->n;
}
void node_split(Node *left, Node *right, int64_t *separator) {
    unsigned mid = left->n / 2;
    right->leaf = left->leaf;
    if (left->leaf) {
        right->next = left->next;
        right->prev = left->id;
        left->next = right->id;
        for (unsigned i = mid; i < left->n; ++i)
            node_insert_value(right, right->n, left->keys[i], left->values[i],
                              left->lengths[i]);
        *separator = right->keys[0];
    } else {
        *separator = left->keys[mid];
        right->n = left->n - mid - 1;
        for (unsigned i = 0; i < right->n; ++i)
            right->keys[i] = left->keys[mid + 1 + i];
        for (unsigned i = 0; i <= right->n; ++i)
            right->child[i] = left->child[mid + 1 + i];
    }
    left->n = mid;
}
void node_merge(Node *left, const Node *right, int64_t separator) {
    if (left->leaf) {
        for (unsigned i = 0; i < right->n; ++i)
            node_insert_value(left, left->n, right->keys[i], right->values[i],
                              right->lengths[i]);
        left->next = right->next;
    } else {
        left->keys[left->n++] = separator;
        unsigned base = left->n;
        for (unsigned i = 0; i < right->n; ++i)
            left->keys[base + i] = right->keys[i];
        for (unsigned i = 0; i <= right->n; ++i)
            left->child[base + i] = right->child[i];
        left->n += right->n;
    }
}
void node_borrow_left(Node *left, Node *right, int64_t separator) {
    if (left->leaf) {
        unsigned i = left->n - 1;
        node_insert_value(right, 0, left->keys[i], left->values[i], left->lengths[i]);
    } else {
        for (unsigned i = right->n; i > 0; --i) right->keys[i] = right->keys[i - 1];
        for (unsigned i = right->n + 1; i > 0; --i)
            right->child[i] = right->child[i - 1];
        right->keys[0] = separator;
        right->child[0] = left->child[left->n];
        ++right->n;
    }
    --left->n;
}
void node_borrow_right(Node *left, Node *right, int64_t separator) {
    if (left->leaf) {
        node_insert_value(left, left->n, right->keys[0], right->values[0],
                          right->lengths[0]);
        node_remove_value(right, 0);
    } else {
        left->keys[left->n++] = separator;
        left->child[left->n] = right->child[0];
        for (unsigned i = 0; i + 1 < right->n; ++i)
            right->keys[i] = right->keys[i + 1];
        for (unsigned i = 0; i < right->n; ++i)
            right->child[i] = right->child[i + 1];
        --right->n;
    }
}
''',
    "src/btree.c": r'''#include "btree_api.h"
#include "node.h"
#include "crc32.h"
#include <stdlib.h>
#include <string.h>

#define TRY(expr) do { int result_ = (expr); if (result_ != BT_OK) return result_; } while (0)

struct BTree { Pager pager; };

static int minimum(Pager *p, uint32_t id, int64_t *key) {
    for (unsigned depth = 0; depth < 64; ++depth) {
        Node n;
        TRY(node_load(p, id, &n));
        if (n.leaf) {
            if (!n.n) return BT_CORRUPT;
            *key = n.keys[0];
            return BT_OK;
        }
        id = n.child[0];
    }
    return BT_CORRUPT;
}

static int refresh(Pager *p, Node *n) {
    for (unsigned i = 0; i < n->n; ++i)
        TRY(minimum(p, n->child[i + 1], &n->keys[i]));
    return BT_OK;
}

int btree_open(const char *path, unsigned order, size_t pool_pages, BTree **out) {
    if (!out) return BT_INVALID;
    *out = NULL;
    if (!path || !*path || order < 4 || order > BTREE_ORDER_MAX ||
        order % 2 || pool_pages < 2) return BT_INVALID;
    BTree *t = calloc(1, sizeof(*t));
    if (!t) return BT_NOMEM;
    int rc = pager_open(&t->pager, path, order, pool_pages);
    if (rc != BT_OK) { free(t); return rc; }
    if (!t->pager.root) {
        Node root;
        rc = node_new(&t->pager, 1, &root);
        if (rc == BT_OK) {
            t->pager.root = root.id;
            rc = node_save(&t->pager, &root);
        }
        if (rc == BT_OK) rc = pager_flush(&t->pager);
    }
    if (rc != BT_OK) {
        (void)pager_close(&t->pager);
        free(t);
        return rc;
    }
    *out = t;
    return BT_OK;
}

int btree_close(BTree *t) {
    if (!t) return BT_INVALID;
    int rc = pager_close(&t->pager);
    free(t);
    return rc;
}
int btree_flush(BTree *t) { return t ? pager_flush(&t->pager) : BT_INVALID; }

static int insert(Pager *p, uint32_t id, int64_t key, const void *v, size_t len,
                  uint32_t *split, int64_t *separator, int *added) {
    Node n;
    TRY(node_load(p, id, &n));
    *split = 0;
    if (n.leaf) {
        unsigned at = node_lower_bound(&n, key);
        if (at < n.n && n.keys[at] == key) {
            memset(n.values[at], 0, BTREE_VALUE_MAX);
            if (len) memcpy(n.values[at], v, len);
            n.lengths[at] = (unsigned char)len;
            return node_save(p, &n);
        }
        node_insert_value(&n, at, key, v, len);
        *added = 1;
    } else {
        unsigned at = node_child_index(&n, key);
        uint32_t right;
        int64_t promoted = 0;
        TRY(insert(p, n.child[at], key, v, len, &right, &promoted, added));
        if (!right) return BT_OK;
        for (unsigned i = n.n; i > at; --i) n.keys[i] = n.keys[i - 1];
        for (unsigned i = n.n + 1; i > at + 1; --i) n.child[i] = n.child[i - 1];
        n.keys[at] = promoted;
        n.child[at + 1] = right;
        ++n.n;
    }
    if (n.n <= p->order) return node_save(p, &n);
    Node right;
    TRY(node_new(p, n.leaf, &right));
    node_split(&n, &right, separator);
    if (n.leaf && right.next) {
        Node next;
        TRY(node_load(p, right.next, &next));
        next.prev = right.id;
        TRY(node_save(p, &next));
    }
    TRY(node_save(p, &n));
    TRY(node_save(p, &right));
    *split = right.id;
    return BT_OK;
}

int btree_put(BTree *t, int64_t key, const void *v, size_t len) {
    if (!t || len > BTREE_VALUE_MAX || (len && !v)) return BT_INVALID;
    Pager *p = &t->pager;
    uint32_t right;
    int64_t separator = 0;
    int added = 0;
    TRY(insert(p, p->root, key, v, len, &right, &separator, &added));
    if (right) {
        Node root;
        TRY(node_new(p, 0, &root));
        root.n = 1;
        root.keys[0] = separator;
        root.child[0] = p->root;
        root.child[1] = right;
        TRY(node_save(p, &root));
        p->root = root.id;
    }
    p->entries += (unsigned)added;
    return BT_OK;
}

static int find_leaf(Pager *p, int64_t key, Node *n) {
    uint32_t id = p->root;
    for (unsigned depth = 0; depth < 64; ++depth) {
        TRY(node_load(p, id, n));
        if (n->leaf) return BT_OK;
        id = n->child[node_child_index(n, key)];
    }
    return BT_CORRUPT;
}

int btree_get(BTree *t, int64_t key, void *v, size_t *len) {
    if (!t || !len) return BT_INVALID;
    Node n;
    TRY(find_leaf(&t->pager, key, &n));
    unsigned at = node_lower_bound(&n, key);
    if (at == n.n || n.keys[at] != key) return BT_NOT_FOUND;
    size_t capacity = *len;
    *len = n.lengths[at];
    if (capacity < *len || (*len && !v)) return BT_INVALID;
    if (*len) memcpy(v, n.values[at], *len);
    return BT_OK;
}

static int rebalance(Pager *p, Node *parent, unsigned at) {
    Node child, sibling;
    TRY(node_load(p, parent->child[at], &child));
    if (child.n >= p->order / 2) return BT_OK;
    if (at > 0) {
        TRY(node_load(p, parent->child[at - 1], &sibling));
        if (sibling.n > p->order / 2) {
            node_borrow_left(&sibling, &child, parent->keys[at - 1]);
            TRY(node_save(p, &sibling));
            return node_save(p, &child);
        }
    }
    if (at < parent->n) {
        TRY(node_load(p, parent->child[at + 1], &sibling));
        if (sibling.n > p->order / 2) {
            node_borrow_right(&child, &sibling, parent->keys[at]);
            TRY(node_save(p, &sibling));
            return node_save(p, &child);
        }
    }
    unsigned left_at = at ? at - 1 : at;
    Node left, right;
    TRY(node_load(p, parent->child[left_at], &left));
    TRY(node_load(p, parent->child[left_at + 1], &right));
    node_merge(&left, &right, parent->keys[left_at]);
    if (left.leaf && left.next) {
        Node next;
        TRY(node_load(p, left.next, &next));
        next.prev = left.id;
        TRY(node_save(p, &next));
    }
    TRY(node_save(p, &left));
    TRY(pager_release(p, right.id));
    for (unsigned i = left_at; i + 1 < parent->n; ++i)
        parent->keys[i] = parent->keys[i + 1];
    for (unsigned i = left_at + 1; i < parent->n; ++i)
        parent->child[i] = parent->child[i + 1];
    --parent->n;
    return BT_OK;
}

static int erase(Pager *p, uint32_t id, int64_t key) {
    Node n;
    TRY(node_load(p, id, &n));
    if (n.leaf) {
        unsigned at = node_lower_bound(&n, key);
        if (at == n.n || n.keys[at] != key) return BT_NOT_FOUND;
        node_remove_value(&n, at);
    } else {
        unsigned at = node_child_index(&n, key);
        TRY(erase(p, n.child[at], key));
        TRY(refresh(p, &n));
        TRY(rebalance(p, &n, at));
        TRY(refresh(p, &n));
    }
    return node_save(p, &n);
}

int btree_delete(BTree *t, int64_t key) {
    if (!t) return BT_INVALID;
    Pager *p = &t->pager;
    TRY(erase(p, p->root, key));
    --p->entries;
    Node root;
    TRY(node_load(p, p->root, &root));
    if (!root.leaf && root.n == 0) {
        p->root = root.child[0];
        TRY(pager_release(p, root.id));
    }
    return BT_OK;
}

int btree_range_scan(BTree *t, int64_t lo, int64_t hi, BTreeVisit visit,
                     void *context, size_t *visited) {
    if (!t || !visit || !visited) return BT_INVALID;
    *visited = 0;
    if (lo > hi) return BT_OK;
    Node n;
    TRY(find_leaf(&t->pager, lo, &n));
    unsigned at = node_lower_bound(&n, lo);
    for (uint32_t hops = 0; hops < t->pager.next_id; ++hops) {
        for (; at < n.n; ++at) {
            if (n.keys[at] > hi) return BT_OK;
            BTreeCursor entry;
            entry.key = n.keys[at];
            entry.value_len = n.lengths[at];
            memcpy(entry.value, n.values[at], BTREE_VALUE_MAX);
            ++*visited;
            if (visit(&entry, context)) return BT_OK;
        }
        if (!n.next) return BT_OK;
        TRY(node_load(&t->pager, n.next, &n));
        if (!n.leaf) return BT_CORRUPT;
        at = 0;
    }
    return BT_CORRUPT;
}

int btree_stats(BTree *t, BTreeStats *out) {
    if (!t || !out) return BT_INVALID;
    Pager *p = &t->pager;
    memset(out, 0, sizeof(*out));
    uint32_t id = p->root;
    do {
        Node n;
        TRY(node_load(p, id, &n));
        if (++out->height > 64) return BT_CORRUPT;
        if (n.leaf) break;
        id = n.child[0];
    } while (1);
    out->entries = p->entries;
    out->live_pages = p->next_id - 1 - p->free_count;
    out->free_pages = p->free_count;
    out->file_pages = p->next_id;
    for (size_t i = 0; i < p->capacity; ++i)
        if (p->frames[i].pins) ++out->pinned_pages;
    out->cache_hits = p->hits;
    out->cache_misses = p->misses;
    out->evictions = p->evictions;
    out->dirty_writes = p->writes;
    return BT_OK;
}

typedef struct {
    Pager *p;
    unsigned char *seen;
    uint32_t previous, expected_next;
    unsigned leaf_depth;
    uint64_t entries;
} Audit;
typedef struct { int64_t min, max; uint64_t count; } Bounds;

static int audit_node(Audit *a, uint32_t id, unsigned depth, Bounds *bounds) {
    if (!id || id >= a->p->next_id || a->seen[id] || depth > 64) return BT_CORRUPT;
    a->seen[id] = 1;
    Node n;
    TRY(node_load(a->p, id, &n));
    if ((id != a->p->root && n.n < a->p->order / 2) ||
        (id == a->p->root && !n.leaf && !n.n)) return BT_CORRUPT;
    for (unsigned i = 1; i < n.n; ++i)
        if (n.keys[i - 1] >= n.keys[i]) return BT_CORRUPT;
    bounds->count = 0;
    if (n.leaf) {
        if (n.prev != a->previous || (a->previous && a->expected_next != id) ||
            (a->leaf_depth && a->leaf_depth != depth)) return BT_CORRUPT;
        a->previous = id;
        a->expected_next = n.next;
        a->leaf_depth = depth;
        a->entries += n.n;
        bounds->count = n.n;
        if (n.n) { bounds->min = n.keys[0]; bounds->max = n.keys[n.n - 1]; }
        return BT_OK;
    }
    Bounds before = {0};
    for (unsigned i = 0; i <= n.n; ++i) {
        Bounds child = {0};
        TRY(audit_node(a, n.child[i], depth + 1, &child));
        if (!child.count || (i && (before.max >= child.min ||
                                  n.keys[i - 1] != child.min))) return BT_CORRUPT;
        if (!i) bounds->min = child.min;
        bounds->max = child.max;
        bounds->count += child.count;
        before = child;
    }
    return BT_OK;
}

int btree_verify_invariants(BTree *t) {
    if (!t) return BT_INVALID;
    Pager *p = &t->pager;
    Audit a = {.p = p};
    a.seen = calloc(p->next_id, 1);
    if (!a.seen) return BT_NOMEM;
    Bounds b = {0};
    int rc = audit_node(&a, p->root, 1, &b);
    if (rc == BT_OK && (a.entries != p->entries || a.expected_next)) rc = BT_CORRUPT;
    uint32_t id = p->free_head, count = 0;
    while (rc == BT_OK && id) {
        if (id >= p->next_id || a.seen[id]) { rc = BT_CORRUPT; break; }
        a.seen[id] = 1;
        PageFrame *f;
        rc = pager_pin(p, id, &f);
        if (rc != BT_OK) break;
        if (read_u32(f->bytes) != 0x46524545u) rc = BT_CORRUPT;
        id = read_u32(f->bytes + 4);
        pager_unpin(f, 0);
        ++count;
    }
    if (rc == BT_OK && count != p->free_count) rc = BT_CORRUPT;
    for (uint32_t i = 1; rc == BT_OK && i < p->next_id; ++i)
        if (!a.seen[i]) rc = BT_CORRUPT;
    free(a.seen);
    return rc;
}
''',
}
