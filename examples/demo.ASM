; CMStudio 自动化演示程序（只用 MXJ2 基础指令系统，无需新增指令）
; 功能：R0 = IOL + [0260h]（= IOL 低字节 + 55h），存 0261h 并输出到 IOH
; 与官方 MXJ2.ASM 同构，只为演示自动化流程

#LOAD "MXJ2.IS"
#SET RAM 0260h = 5500h

        org   0
start:  in    r0, iol        ; R0 = IOL 开关输入
        add   r0, 0260h      ; R0 = R0 + [0260h]
        sta   0261h, r0      ; [0261h] = R0
        out   ioh, 0261h     ; IOH = [0261h]
        jmp   start          ; 循环（全速运行需外部暂停）
        end
