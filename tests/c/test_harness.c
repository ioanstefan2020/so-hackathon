// SPDX-License-Identifier: GPL-2.0
/* Proves the harness itself works: every macro passes on true input. */
#include "check.h"

static void test_macros_pass(void)
{
	CHECK(1 + 1 == 2);
	CHECK_EQ(10000ULL, 10 * 1000);
	CHECK_STR_EQ("pitwall", "pitwall");
}

int main(void)
{
	RUN(test_macros_pass);
	return check_report();
}
