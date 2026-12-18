"""Build a graph variant for the pinned 4.26 weights only."""
from hashlib import sha256

def fuse(param):
    if sha256(param).hexdigest() != 'a08a2bbe1cff44baad19a3ba9cef2a7b5db47b02300386de2422e5fc9f8459f2':
        raise ValueError('Use the unmodified TNTwise 20250112 RIFE 4.26 graph')
    lines=param.decode().splitlines()[2:]
    out=[]
    i=0
    count=0
    while i<len(lines):
        a=lines[i].split()
        if a[0]=='BinaryOp' and a[5].endswith('.beta'):
            b=lines[i+1].split()
            c=lines[i+2].split()
            assert a[7]=='0=2' and b[0]=='BinaryOp' and b[4]==a[6] and len(b)==7
            assert c[0]=='ReLU' and c[4]==b[6] and float(c[6][2:])==0.2
            out.append(f'Residual residual_{count} 3 1 {a[4]} {a[5]} {b[5]} {c[5]}')
            count+=1
            i+=3
        else:
            out.append(lines[i])
            i+=1
    assert count==40
    return '7767517\n310 407\n'+'\n'.join(out)+'\n'
