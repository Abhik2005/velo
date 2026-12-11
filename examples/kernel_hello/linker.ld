/* linker.ld — kernel link layout for examples/kernel_hello (Task 86.7).
 *
 * Loads the kernel at 1 MiB (the conventional Multiboot/Limine address):
 * Multiboot2 header first in .text, then the _start stub, then all Velo
 * code/rodata/data from the freestanding object.
 */
ENTRY(_start)
SECTIONS
{
    . = 0x100000;
    .text : {
        *(.multiboot2)
        *(.text._start)
        *(.text*)
    }
    .rodata : {
        *(.rodata*)
    }
    .data : {
        *(.data*)
    }
    .bss : {
        *(COMMON)
        *(.bss*)
    }
}
