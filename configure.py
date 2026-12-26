import os, time, select, sys
DEV='/dev/hidraw3'
# keyPos -> (mode, media_code_byte) ; mode 0 = unset, mode 3 = multimedia [4, code, 0, 0]
# press test 2026-12-27: device emits the written code verbatim, vendor legacy table vol+/- is swapped vs standard
PLAN={1:(0,0),2:(0,0),3:(0,0),
      4:(3,234),  # volume down (standard consumer 0xEA; vendor table is swapped)
      5:(3,226),  # mute
      6:(3,233),  # volume up (standard consumer 0xE9; vendor table is swapped)
      7:(3,182),  # previous
      8:(3,205),  # play/pause
      9:(3,181)}  # next
def send(fd,payload):
    pkt=bytes([len(payload)])+bytes(payload)
    pkt=pkt+bytes(64-len(pkt))
    for _ in range(2):
        os.write(fd,pkt); time.sleep(0.03)
def drain(fd,secs=2.5):
    out=[]; end=time.time()+secs
    while time.time()<end:
        r,_,_=select.select([fd],[],[],0.4)
        if r:
            try: out.append(os.read(fd,64))
            except BlockingIOError: pass
    return out
fd=os.open(DEV, os.O_RDWR|os.O_NONBLOCK)
print('--- before ---')
send(fd,[85])
for d in drain(fd): print(d[:13].hex(' '))
for pos in sorted(PLAN):
    mode,code=PLAN[pos]
    payload=[pos,mode]+([4,code,0,0] if mode==3 else [0,0,0,0])+[0]*6
    assert len(payload)==12
    send(fd,payload); time.sleep(0.05)
    drain(fd,0.3)
print('--- after ---')
send(fd,[85])
for d in drain(fd): print(d[:13].hex(' '))
os.close(fd)
