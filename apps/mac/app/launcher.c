/* Spacedive app launcher: starts Python inside this process, so macOS attributes Accessibility, keyboard,
 * microphone and speech permissions to Spacedive.app itself (not to a Python binary).
 *
 * Nothing about the machine is compiled in. On first start (or after an update) it runs
 * Resources/bootstrap.sh, which installs Python and the libraries under ~/Library/Application Support/Spacedive
 * and records their paths in runtime/paths. Then it loads libpython at run time and calls Py_BytesMain.
 */
#include <dlfcn.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

static char home[PATH_MAX], res[PATH_MAX], pyhome[PATH_MAX], site[PATH_MAX], src[PATH_MAX];

static int read_line(FILE *f, char *out, size_t n) {
    if (!fgets(out, (int)n, f)) return 0;
    out[strcspn(out, "\r\n")] = 0;
    return out[0] != 0;
}

static int read_paths(void) {
    char p[PATH_MAX];
    snprintf(p, sizeof p, "%s/runtime/paths", home);
    FILE *f = fopen(p, "r");
    if (!f) return 0;
    int ok = read_line(f, pyhome, sizeof pyhome) && read_line(f, site, sizeof site);
    fclose(f);
    return ok;
}

static int read_src(void) {
    char p[PATH_MAX];
    snprintf(p, sizeof p, "%s/runtime/src", home);
    FILE *f = fopen(p, "r");
    if (!f) return 0;
    int ok = read_line(f, src, sizeof src);
    fclose(f);
    return ok && access(src, R_OK) == 0;
}

static int version_matches(void) {
    char a[PATH_MAX], b[PATH_MAX], va[64] = "", vb[64] = "x";
    snprintf(a, sizeof a, "%s/VERSION", res);
    snprintf(b, sizeof b, "%s/runtime/version", home);
    FILE *f = fopen(a, "r"); if (f) { read_line(f, va, sizeof va); fclose(f); }
    f = fopen(b, "r"); if (f) { read_line(f, vb, sizeof vb); fclose(f); }
    return strcmp(va, vb) == 0;
}

int main(int argc, char **argv) {
    const char *h = getenv("AUTODO_HOME");    /* AUTODO_HOME still works */
    if (!h || !*h) h = getenv("SPACEDIVE_HOME");
    char exe[PATH_MAX], real[PATH_MAX];
    uint32_t sz = sizeof exe;
    if (_NSGetExecutablePath(exe, &sz) != 0 || !realpath(exe, real)) return 2;
    char *slash = strrchr(real, '/');          /* …/Contents/MacOS/<Name> */
    const char *name = slash ? slash + 1 : "Spacedive";
    /* user data: ~/Library/Application Support/<Name> (Spacedive.app → Spacedive, Spacedive.app → Spacedive) */
    if (h && *h) snprintf(home, sizeof home, "%s", h);
    else snprintf(home, sizeof home, "%s/Library/Application Support/%s", getenv("HOME") ? getenv("HOME") : "", name);
    if (slash) *slash = 0;
    snprintf(res, sizeof res, "%s/../Resources", real);

    if (!read_paths() || !version_matches()) {
        pid_t pid = fork();
        if (pid == 0) {
            char script[PATH_MAX];
            snprintf(script, sizeof script, "%s/bootstrap.sh", res);
            setenv("SPACEDIVE_HOME", home, 1);
            setenv("AUTODO_HOME", home, 1);
            setenv("SPACEDIVE_RESOURCES", res, 1);
            execl("/bin/sh", "sh", script, (char *)NULL);
            _exit(127);
        }
        int status = 0;
        if (pid < 0 || waitpid(pid, &status, 0) < 0 || !WIFEXITED(status) || WEXITSTATUS(status) != 0) return 3;
        if (!read_paths()) return 3;
    }

    char libpath[PATH_MAX], entry[PATH_MAX], venv[PATH_MAX], pypath[PATH_MAX * 2];
    /* install.sh keeps the source outside the app (runtime/src holds its path), so updating the code never
     * changes the signed app and macOS keeps its permissions. Without that file: the copy inside the app. */
    if (!read_src()) snprintf(src, sizeof src, "%s/src", res);
    snprintf(entry, sizeof entry, "%s/apps/mac/scripts/spacedive-entry.py", src);
    snprintf(venv, sizeof venv, "%s/venv", home);
    snprintf(pypath, sizeof pypath, "%s:%s", src, site);
    setenv("PYTHONHOME", pyhome, 1);
    setenv("PYTHONPATH", pypath, 1);
    setenv("VIRTUAL_ENV", venv, 1);
    setenv("SPACEDIVE_HOME", home, 1);
    setenv("AUTODO_HOME", home, 1);
    setenv("SPACEDIVE_SITE", site, 1);
    chdir(home);

    snprintf(libpath, sizeof libpath, "%s/lib/libpython3.12.dylib", pyhome);
    void *lib = dlopen(libpath, RTLD_NOW | RTLD_GLOBAL);
    if (!lib) { fprintf(stderr, "Spacedive: cannot load %s: %s\n", libpath, dlerror()); return 4; }
    int (*bytes_main)(int, char **) = (int (*)(int, char **))dlsym(lib, "Py_BytesMain");
    if (!bytes_main) return 5;

    /* argv for Python: <exe> <entry> [args]; a double-click passes none, so default to the everyday mode. */
    char *args[64];
    int n = 0;
    args[n++] = argv[0];
    args[n++] = entry;
    if (argc <= 1 || (argc > 1 && strncmp(argv[1], "-psn", 4) == 0)) {
        args[n++] = "--shortcut";  /* replies are spoken or not by the Voice setting, never forced quiet here */
    } else {
        for (int i = 1; i < argc && n < 62; i++) args[n++] = argv[i];
    }
    args[n] = NULL;
    return bytes_main(n, args);
}
