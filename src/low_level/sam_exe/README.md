# Sam's host program (Windows build)

`sam_arm.exe` is Sam's "Calculation and Connection" C++ program from his repo (his commit `0836ac26f8fc52d31d386e72e24f4017663a2574`, "V2", 20 Nov 2026), cross-compiled for 64-bit Windows with
MinGW-w64 (static, so it needs no DLLs): `x86_64-w64-mingw32-g++ -std=c++17 -O2 -static -pthread main.cpp "Analysis and Connection/Analysis.cpp" "Analysis and Connection/Connection.cpp" "Angle Sending/PacketTransfer.cpp" "InverseKimCalc/NextAngleSet.cpp"`.
It is his code unchanged. Ask Sam for his own build when he has one, and replace this file.

How it is called (his `main()`): it reads STANDARD INPUT: one JSON value, then the baud rate, then the COM port name. It exits 0 when every packet was acknowledged and 1 otherwise, with the reason printed.
Our `ExeSender` (src/low_level/lowlevel.py) does exactly this: `launch.py --exe src/low_level/sam_exe/sam_arm.exe --exe-port COM5`.

Not in this version: the magnet. It ignores a `"Tool"` field and always sends the end-effector bit as off.
