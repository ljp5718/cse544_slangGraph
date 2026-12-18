/* A compiled extension that opens a file with the C library directly (throwaway probe). */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>

static PyObject *read_first_byte(PyObject *self, PyObject *args) {
    const char *path;
    if (!PyArg_ParseTuple(args, "s", &path)) return NULL;
    int fd = open(path, O_RDONLY);
    if (fd < 0) return PyLong_FromLong(-errno);
    unsigned char c = 0;
    ssize_t n = read(fd, &c, 1);
    close(fd);
    return PyLong_FromLong(n == 1 ? c : -1);
}

static PyMethodDef METHODS[] = {
    {"read_first_byte", read_first_byte, METH_VARARGS, "Read one byte of a file, in C."},
    {NULL, NULL, 0, NULL}};
static struct PyModuleDef MODULE = {PyModuleDef_HEAD_INIT, "nativeio", NULL, -1, METHODS};
PyMODINIT_FUNC PyInit_nativeio(void) { return PyModule_Create(&MODULE); }
