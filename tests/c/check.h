/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Minimal unit-test harness for C code in this repo.
 *
 *	#include "check.h"
 *
 *	static void test_buckets(void)
 *	{
 *		CHECK_EQ(duration_bucket(0), 0);
 *		CHECK(x > 3);
 *	}
 *
 *	int main(void)
 *	{
 *		RUN(test_buckets);
 *		return check_report();
 *	}
 *
 * A failed CHECK prints file:line and the values, and the test continues,
 * so one run shows every failure.
 */
#ifndef TESTS_C_CHECK_H
#define TESTS_C_CHECK_H

#include <stdio.h>
#include <string.h>

static int check_failures;
static int check_count;

#define CHECK(cond)                                                            \
	do {                                                                   \
		check_count++;                                                 \
		if (!(cond)) {                                                 \
			check_failures++;                                      \
			fprintf(stderr, "%s:%d: CHECK failed: %s\n", __FILE__, \
				__LINE__, #cond);                              \
		}                                                              \
	} while (0)

#define CHECK_EQ(a, b)                                                 \
	do {                                                           \
		unsigned long long check_a_ = (unsigned long long)(a); \
		unsigned long long check_b_ = (unsigned long long)(b); \
		check_count++;                                         \
		if (check_a_ != check_b_) {                            \
			check_failures++;                              \
			fprintf(stderr,                                \
				"%s:%d: CHECK_EQ failed: %s == %s "    \
				"(%llu != %llu)\n",                    \
				__FILE__, __LINE__, #a, #b, check_a_,  \
				check_b_);                             \
		}                                                      \
	} while (0)

#define CHECK_STR_EQ(a, b)                                                  \
	do {                                                                \
		const char *check_a_ = (a);                                 \
		const char *check_b_ = (b);                                 \
		check_count++;                                              \
		if (!check_a_ || !check_b_ || strcmp(check_a_, check_b_)) { \
			check_failures++;                                   \
			fprintf(stderr,                                     \
				"%s:%d: CHECK_STR_EQ failed:\n"             \
				"  got:      \"%s\"\n"                      \
				"  expected: \"%s\"\n",                     \
				__FILE__, __LINE__,                         \
				check_a_ ? check_a_ : "(null)",             \
				check_b_ ? check_b_ : "(null)");            \
		}                                                           \
	} while (0)

#define RUN(fn)                                                            \
	do {                                                               \
		int check_before_ = check_failures;                        \
		fn();                                                      \
		fprintf(stderr, "%s %s\n",                                 \
			check_failures == check_before_ ? "PASS" : "FAIL", \
			#fn);                                              \
	} while (0)

static inline int check_report(void)
{
	fprintf(stderr, "%d checks, %d failed\n", check_count, check_failures);
	return check_failures ? 1 : 0;
}

#endif /* TESTS_C_CHECK_H */
