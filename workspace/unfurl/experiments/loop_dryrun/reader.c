/* The user's binary example (2026-12-07):
 *   open("abc.txt"); read env["debug"]; if debug == false then exit
 * Compiled and stepped by binary_step.py; the analysis does not use this source. */
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int main(void) {
    int fd = open("abc.txt", O_RDONLY);           /* opened first */
    const char *debug = getenv("DEBUG");           /* no system call: the environment is in memory */
    if (debug == NULL || strcmp(debug, "false") == 0)
        return 0;                                   /* ends here: abc.txt is never used */
    char buf[128];
    ssize_t n = read(fd, buf, sizeof buf - 1);      /* first use of abc.txt */
    if (n > 0) {
        buf[n] = 0;
        printf("reader printed: %s", buf);
    }
    return 0;
}
