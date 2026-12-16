#include "node.h"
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
        right->next = 0;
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