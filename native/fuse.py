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
    layers = [line.split() for line in out]
    simplify_inputs(layers)
    return fuse_refinements(layers)


def simplify_inputs(layers):
    """Eliminate full-frame temporaries before the first flow block."""
    # The export creates a spatial timestep as (RGB[0] * 0 + 1) * in2.
    # The worker already supplies a padded, half-stored map in in2 and RGB
    # comes from finite byte inputs. Multiplication by one is exact.
    start = next(i for i, row in enumerate(layers) if row[1] == '/Concat')
    assert [row[1] for row in layers[start:start+5]] == [
        '/Concat', '/Slice', '/Mul', '/Add', '/Mul_1']
    split = layers[start+5]
    assert split[:5] == ['Split', 'splitncnn_0', '1', '5', '/Mul_1_output_0']
    for index, blob in enumerate(layers[start][4:6]):
        branch = next(row for row in layers if row[1] == f'splitncnn_input{index}')
        assert branch[3] == '7' and branch[-1] == blob
        branch[3] = '6'
        branch.pop()
    split[4] = 'in2'
    del layers[start:start+5]

    # Bilinear interpolation operates independently per channel. Preserve
    # the order, parameters and half-storage boundaries, but concatenate only
    # the 1/16-resolution results instead of 15 full-resolution channels.
    start = next(i for i, row in enumerate(layers) if row[1] == '/Concat_1')
    concat, resize = layers[start:start+2]
    assert concat[:4] == ['Concat', '/Concat_1', '5', '1']
    assert resize[:5] == ['Interp', '/block0/Resize', '1', '1', concat[9]]
    reduced = []
    for index, source in enumerate(concat[4:9]):
        name = f'/block0/ResizeInput{index}'
        reduced.append(['Interp', name, '1', '1', source, name + '_output_0', *resize[6:]])
    layers[start:start+2] = reduced + [[*concat[:4], *(row[5] for row in reduced), resize[5], *concat[10:]]]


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

    # The final 2x pixel shuffle takes each consecutive group of four
    # deconvolution channels to one output channel. Only motion and mask are
    # consumed at this stage. Resize_2 has unit scale in this pinned graph.
    tail = next(i for i, row in enumerate(layers) if row[1] == '/block4/lastconv/lastconv.1/DepthToSpace')
    assert layers[tail][0] == 'PixelShuffle' and layers[tail][6:] == ['0=2']
    assert layers[tail+1][1] == '/block4/Resize_2' and layers[tail+1][6:] == ['0=2']
    sources = [row[4] for row in layers[tail:] if row[0] == 'rife.Warp']
    flow = next(row[4] for row in layers[tail:] if row[1] == '/Add_4')
    assert len(sources) == 2 and layers[-1][6] == 'out0'
    layers[tail:] = [['FinalBlend', '/FinalBlend', '4', '1', *sources, flow, layers[tail][4], 'out0']]

    # Replace full-size bilinear resize, crop and flow update together.
    # Keep the packed flow split, and generate only sampled auxiliary pixels.
    for block in range(4):
        end = next(i for i, row in enumerate(layers) if row[1] == f'splitncnn_{14 + 10 * block}')
        up, branch, crop, update = layers[end-4:end]
        assert [up[0], branch[0], crop[0]] == ['Interp', 'Split', 'Crop']
        assert branch[5] == layers[end+1][9] and update[4 + int(update[2])] == layers[end][4]
        assert update[0] == ('BinaryOp' if not block else 'Eltwise')
        assert float(up[7][2:]) == float(up[8][2:]) == 16 >> block
        inputs = [up[4]] + ([update[4]] if block else [])
        layers[end-4:end] = [[
            'FlowUpdate', f'/block{block}/FlowUpdate', str(len(inputs)), '2',
            *inputs, branch[5], layers[end][4], f'0={16 >> block}'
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
