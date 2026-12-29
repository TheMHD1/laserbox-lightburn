; POWERED TEST. Original Makeblock Laserbox with the Laserbox LIVE profile ONLY.
; Air ON. S100 of 1000 = 10 percent. F480 = 8 mm/s. One pass.
; 8 mm square plus three 4 mm lines. Bed center at X245 Y145.
; Confirm material thickness and placement. Use only under direct supervision.
G21 G90 G94
M5
M8
M4 S0
G0 X241 Y141
G1 X249 Y141 S100 F480
G1 X249 Y149 S100
G1 X241 Y149 S100
G1 X241 Y141 S100
G1 S0
G0 X243 Y143
G1 X247 Y143 S100 F480
G1 S0
G0 X247 Y145
G1 X243 Y145 S100 F480
G1 S0
G0 X243 Y147
G1 X247 Y147 S100 F480
G1 S0
M5
M2
