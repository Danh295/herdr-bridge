#!/bin/bash
# Throwaway fake agent: prints its terminal size and echoes every line typed into it.
echo "fake agent ready size=$(stty size)"
while :; do
  if read -r -t 2 line; then echo "got: $line"; fi
  echo "tick $(date +%H:%M:%S) size=$(stty size)"
done
