#!/bin/bash
# Mac: double-click this file to switch the public link off. CertiGuard keeps running locally.
cd "$(dirname "$0")" && ./scripts/go_offline.sh
echo; read -r -p "Press Enter to close this window. "
