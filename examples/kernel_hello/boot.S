/*
 * boot.S — Multiboot2 entry stub for the Velo kernel (Task 86.7).
 *
 * Boot protocol contract (Multiboot2 spec, and QEMU's PVH loader):
 * control arrives in 32-bit protected mode, flat 32-bit segments,
 * paging disabled, stack unspecified, interrupts off. This stub:
 *
 *   1. installs a kernel-owned 32-bit stack,
 *   2. builds identity page tables mapping the first 1 GiB with 2 MiB
 *      pages (covers the 1 MiB kernel image and the VGA buffer at
 *      0xB8000),
 *   3. enables PAE + long mode (EFER.LME) and paging,
 *   4. far-jumps through the 64-bit code segment into long mode,
 *   5. installs a 16-byte-aligned 64-bit stack and calls `kmain`
 *      (the Velo entry point), then halts forever if it returns.
 *
 * A Multiboot2 header (GRUB, or Limine's Multiboot2 support) discovers
 * the image; the PVH ELF note (XEN_ELFNOTE_PHYS32_ENTRY) lets QEMU's
 * `-kernel` loader discover the same entry point. Both point at the
 * 32-bit `_start` below.
 */

	.section .multiboot2, "a"
	.align 8
	.globl multiboot2_header
multiboot2_header:
	.long 0xE85250D6                  /* Multiboot2 magic */
	.long 0                           /* architecture: i386 (protected) */
	.long multiboot2_header_end - multiboot2_header
	.long -(0xE85250D6 + (multiboot2_header_end - multiboot2_header))
	/* End tag */
	.short 0                          /* type: end */
	.short 0                          /* flags */
	.long 8                           /* size */
multiboot2_header_end:

	/* PVH ELF note for QEMU `-kernel` (XEN_ELFNOTE_PHYS32_ENTRY = 18,
	 * owner "Xen", desc = physical entry address). */
	.section .note.pvh, "a", @note
	.align 4
	.long 4                           /* namesz: "Xen\0" */
	.long 8                           /* descsz: one 64-bit address */
	.long 18                          /* XEN_ELFNOTE_PHYS32_ENTRY */
	.ascii "Xen\0"
	.quad _start

	.section .text._start, "ax"
	.globl _start
	.type _start, @function
	.code32
_start:
	cli
	mov $kernel_stack_top, %esp       /* kernel-owned stack */
	and $-16, %esp

	/* Identity-map the first 1 GiB with 2 MiB pages:
	 *   PML4[0] -> PDPT[0] -> PD[0..511] (2 MiB pages, present+writable). */
	mov $page_tables, %edi
	xor %eax, %eax
	mov $4096, %ecx                   /* 16 KiB of tables = 4096 dwords */
	rep stosl                         /* zero tables (32-bit stores) */

	mov $page_tables, %edx            /* edx = PML4 base */
	mov %edx, %ebx
	add $4096, %ebx                   /* ebx = PDPT base */
	mov %ebx, (%edx)                  /* PML4[0] = PDPT */
	orl $0x03, (%edx)                 /* PML4[0] |= present+writable */
	mov %ebx, %edi
	add $4096, %edi                   /* edi = PD base */
	mov %edi, (%ebx)                  /* PDPT[0] = PD */
	orl $0x03, (%ebx)                 /* PDPT[0] |= present+writable */
	xor %ecx, %ecx                    /* i = 0..511 */
1:	mov %ecx, %eax
	shl $21, %eax                     /* i * 2 MiB */
	or $0x83, %eax                    /* present | writable | PS */
	mov %eax, (%edi, %ecx, 8)
	inc %ecx
	cmp $512, %ecx
	jb 1b

	/* Load the 64-bit GDT while still unpaged (register-indirect: the
	 * only operand form that encodes identically in 32-bit and 64-bit
	 * assembly), then enable PAE/long mode and paging. */
	mov $gdtdesc, %eax
	lgdt (%eax)

	/* Enable PAE, load CR3, set EFER.LME, enable paging (CR0.PG|PE). */
	mov $page_tables, %eax
	mov %eax, %cr3
	mov $0x20, %eax                   /* CR4.PAE */
	mov %eax, %cr4
	mov $0xC0000080, %ecx             /* IA32_EFER */
	rdmsr
	or $0x100, %eax                   /* EFER.LME */
	wrmsr
	mov %cr0, %eax
	or $0x80000001, %eax              /* CR0.PG | CR0.PE */
	mov %eax, %cr0
	ljmp $0x08, $long_mode_start      /* 0x08 = 64-bit code segment */

	.code64
long_mode_start:
	mov $0x10, %ax                    /* 0x10 = 64-bit data segment */
	mov %ax, %ds
	mov %ax, %es
	mov %ax, %ss
	mov $kernel_stack_top, %rsp
	and $-16, %rsp                    /* SysV 16-byte stack alignment */
	call kmain
1:	hlt
	jmp 1b
	.size _start, . - _start

	.section .data
	.align 8
gdt:
	.quad 0                           /* null descriptor */
	.quad 0x00209A0000000000          /* 64-bit code: base 0, limit 0 */
	.quad 0x0000920000000000          /* 64-bit data: base 0, limit 0 */
gdt_end:
gdtdesc:
	.word gdt_end - gdt - 1
	.long gdt

	.section .bss
	.align 4096
page_tables:
	.space 16384                      /* PML4 + PDPT + PD + spare */

	.align 16
kernel_stack:
	.space 16384                      /* 16 KiB stack */
kernel_stack_top:
