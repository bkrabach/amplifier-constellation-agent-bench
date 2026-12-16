#include "btree_api.h"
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
            if (len) memcpy(n.values[at], v, len);
            if (len > n.lengths[at]) n.lengths[at] = (unsigned char)len;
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

/* Repair a single deficient child; all node objects are detached page copies. */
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
    if (!root.leaf && root.n == 0 && root.child[0] == 0) {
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
            if (n.keys[at] >= hi) return BT_OK;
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