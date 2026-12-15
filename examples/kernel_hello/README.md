# kernel_hello — bare-metal Velo kernel (Task 86.7)

A minimal "Hello from Velo kernel!" operating-system kernel written
entirely in Velo against the freestanding runtime
(`runtime/velo_freestanding.h`): no `std.*` imports, no hosted libc, no
OS allocator calls.

| File | Role |
| --- | --- |
| `kernel.vl` | Velo kernel: COM1 (0x3F8) serial output via inline `asm(...)` `inb`/`outb`, VGA text buffer (0xB8000) writes via `volatile_write` MMIO, and a buffer-backed `zone(slab, 256)` arena over static storage. Entry point: `kmain`. |
| `boot.S` | Multiboot2 entry stub (+ PVH ELF note for QEMU `-kernel`): builds identity page tables (first 1 GiB, 2 MiB pages), enables PAE/long mode, far-jumps to `long_mode_start`, installs a kernel stack, calls `kmain`. |
| `linker.ld` | Kernel link layout: image at 1 MiB, Multiboot2 header first in `.text`, then the `_start` stub and all Velo code/rodata/data. |

## Build

Requires `bin/velo.exe` (self-hosted compiler) and a cross C toolchain
(`x86_64-elf-gcc` or `clang --target=x86_64-unknown-none-elf`):

```bash
# 1. Assemble the boot stub
x86_64-elf-gcc -c examples/kernel_hello/boot.S -o boot.o

# 2. Compile + link the kernel ELF (Velo driver passes -ffreestanding -nostdlib)
bin/velo.exe build examples/kernel_hello/kernel.vl boot.o \
    --freestanding --target x86_64-elf \
    -T examples/kernel_hello/linker.ld -o kernel.elf
```

Object-only and audit builds (host GCC is enough):

```bash
bin/velo.exe build examples/kernel_hello/kernel.vl --freestanding -c -o kernel.o
bin/velo.exe emit-c  examples/kernel_hello/kernel.vl --freestanding --no-line-directives -o kernel.c
gcc -ffreestanding -nostdlib -Werror -Os -I runtime -c kernel.c
```

## Run in QEMU

```bash
qemu-system-x86_64 -kernel kernel.elf -serial stdio -display none -no-reboot -m 64
# expect on the serial console:
#   Hello from Velo kernel!
#   [zone arena ok]
```

## Verification

`tests/test_freestanding_kernel.py` gates this example:

- `velo check --freestanding` passes; emitted C includes
  `velo_freestanding.h` only (no `<stdio.h>`/`<stdlib.h>`), with
  `volatile` MMIO, `__asm__ volatile`, and `zone_enter_buffer` present.
- Host `gcc -ffreestanding -nostdlib -Werror -Os` compiles the emitted C
  cleanly; `nm -u` shows zero libc references (only the freestanding
  runtime's weak `velo_kernel_panic` hook and zone state).
- `velo build --freestanding --target x86_64-elf -T linker.ld` links
  `kernel.vl` + `boot.o` into an ELF64 kernel containing the Multiboot2
  header, `_start`, `kmain`, and the `"Hello from Velo kernel!"` string,
  and `test_qemu_boot_smoke` boots the kernel in `qemu-system-x86_64` to
  confirm serial `"Hello from Velo kernel!"` output when QEMU is present.
