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
    return fuse_refinements([line.split() for line in out])


def fuse_refinements(layers):
    """Replace only the four refinement inputs. Keep every learned layer."""
    for block in range(4):
        previous = f'/block{block}'
        current = f'/block{block + 1}'
        # Retain one branch for the next flow update, one for the fused layer.
        resize = next(row for row in layers if row[1] == f'splitncnn_{13 + block * 10}')
        flow = next(row for row in layers if row[1] == f'splitncnn_{14 + block * 10}')
        assert resize[3] == '3' and flow[3] == '6'
        resize[3], resize[5:] = '2', resize[6:]
        flow[3], flow[5:] = '2', flow[5:7]

        layers = [row for row in layers if row[1] not in (previous + '/Slice_1', previous + '/Slice_2')]
        start = layers.index(flow) + 1
        end = next(i for i, row in enumerate(layers) if row[1] == current + '/Concat')
        chain = layers[start:end+1]
        assert all(row[0] in ('Crop', 'rife.Warp', 'Concat', 'Interp', 'BinaryOp') for row in chain)
        sources = [row[4] for row in chain if row[0] == 'rife.Warp']
        assert len(sources) == 4
        timestep = next(row[8] for row in chain if row[0] == 'Concat')
        layers[start:end+1] = [[
            'RefineInput', current + '/RefineInput', '7', '1',
            *sources, timestep, resize[5], flow[6], chain[-1][6], f'0={8 >> block}'
        ]]

    # Split layers give every intermediate blob exactly one consumer.
    outputs, live = set(), set()
    for row in layers:
        first = 4 + int(row[2])
        for name in row[4:first]:
            live.remove(name)
        for name in row[first:first + int(row[3])]:
            assert name not in outputs
            live.add(name)
            outputs.add(name)
    assert live == {'out0'}
    return f'7767517\n{len(layers)} {len(outputs)}\n' + ''.join(' '.join(row) + '\n' for row in layers)
