// SPDX-License-Identifier: GPL-2.0
/* Runs a fuzz target once on each file named on the command line, without libFuzzer. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size);

int main(int argc, char **argv)
{
	for (int i = 1; i < argc; i++) {
		FILE *file = fopen(argv[i], "rb");
		uint8_t *data = NULL;
		size_t size = 0, chunk;
		uint8_t buffer[4096];

		if (!file) {
			perror(argv[i]);
			return 2;
		}
		while ((chunk = fread(buffer, 1, sizeof(buffer), file))) {
			uint8_t *grown = realloc(data, size + chunk);

			if (!grown) {
				perror("realloc");
				return 2;
			}
			data = grown;
			for (size_t j = 0; j < chunk; j++)
				data[size + j] = buffer[j];
			size += chunk;
		}
		if (ferror(file)) {
			perror(argv[i]);
			fclose(file);
			free(data);
			return 2;
		}
		fclose(file);
		LLVMFuzzerTestOneInput(data, size);
		free(data);
	}
	return 0;
}
