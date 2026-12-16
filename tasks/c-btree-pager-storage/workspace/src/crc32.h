#ifndef CRC32_H
#define CRC32_H
#include <stddef.h>
#include <stdint.h>
uint32_t crc32_bytes(const unsigned char *data, size_t length);
uint32_t read_u32(const unsigned char *p);
void write_u32(unsigned char *p, uint32_t v);
uint64_t read_u64(const unsigned char *p);
void write_u64(unsigned char *p, uint64_t v);
#endif