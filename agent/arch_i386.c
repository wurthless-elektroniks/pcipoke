/* arch_i386.c - process entry point for i386.
 *
 * The kernel starts _start with argc, argv[] and envp[] on the stack. Pass
 * the stack pointer to start_c() (agent.c, or a test program) on a 16-byte
 * aligned stack. start_c() never returns.
 */
__asm__(".globl _start\n"
        "_start:\n"
        "    xor %ebp, %ebp\n"
        "    mov %esp, %eax\n"
        "    and $-16, %esp\n"
        "    sub $12, %esp\n"
        "    push %eax\n"
        "    call start_c\n"
        "    hlt\n");
