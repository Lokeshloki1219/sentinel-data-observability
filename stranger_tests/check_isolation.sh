#!/bin/sh
# Proves, from inside a tester's container, that it can't see what a stranger shouldn't.
# Prints PASS/FAIL lines; exits 1 on any FAIL. Never prints a key.
fail=0
check() { if [ "$2" = 0 ]; then echo "PASS $1"; else echo "FAIL $1"; fail=1; fi; }

[ ! -e /var/run/docker.sock ] && [ ! -e /run/docker.sock ]; check "no Docker socket" $?

got=$(printf %s "$ANTHROPIC_API_KEY" | sha256sum | cut -d' ' -f1)
[ -n "$ANTHROPIC_API_KEY" ] && [ "$got" = "$EXPECTED_KEY_SHA" ]; check "the Anthropic key is the testers' own key" $?

extra=$(awk '{print $2}' /proc/mounts | grep -Ev '^/$|^/(proc|dev|sys)(/|$)|^/etc/(resolv.conf|hostname|hosts)$' | sort -u)
[ "$extra" = "/out" ]; check "the only folder shared with the host is /out (found: $(echo $extra))" $?

[ -z "$(find / -maxdepth 3 -name .git -not -path '/proc/*' 2>/dev/null)" ]; check "no git repository in the container" $?

[ "$(id -u)" != 0 ]; check "runs as a normal user" $?

exit $fail
