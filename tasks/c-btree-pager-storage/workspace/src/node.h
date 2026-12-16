#ifndef NODE_H
#define NODE_H
#include "pager.h"

/* One extra key/child is reserved for a transient insertion overflow. */
typedef struct {
    uint32_t id, next, prev;
    unsigned leaf, n;
    int64_t keys[BTREE_ORDER_MAX + 1];
    uint32_t child[BTREE_ORDER_MAX + 2];
    unsigned char values[BTREE_ORDER_MAX + 1][BTREE_VALUE_MAX];
    unsigned char lengths[BTREE_ORDER_MAX + 1];
} Node;

int node_load(Pager *p, uint32_t id, Node *n);
int node_save(Pager *p, const Node *n);
int node_new(Pager *p, unsigned leaf, Node *n);
unsigned node_lower_bound(const Node *n, int64_t key);
unsigned node_child_index(const Node *n, int64_t key);
void node_insert_value(Node *n, unsigned at, int64_t key, const void *v, size_t len);
void node_remove_value(Node *n, unsigned at);
void node_split(Node *left, Node *right, int64_t *separator);
void node_merge(Node *left, const Node *right, int64_t separator);
void node_borrow_left(Node *left, Node *right, int64_t separator);
void node_borrow_right(Node *left, Node *right, int64_t separator);
#endif