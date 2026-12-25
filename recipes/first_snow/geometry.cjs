// Run the pinned HTML's exact geometry in an isolated, network-free VM.
const fs = require('node:fs');
const vm = require('node:vm');
const {TextEncoder} = require('node:util');
const html = fs.readFileSync(process.argv[2], 'utf8');
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]);
if (scripts.length !== 4) throw Error('Unexpected source script structure');
const stop = scripts[1].indexOf('let current;function draw()');
if (stop < 0) throw Error('Geometry boundary missing');
const sandbox = {TextEncoder, navigator:{userAgent:'Offline Node'}, name:process.argv[3]};
sandbox.window=sandbox;
sandbox.self=sandbox;
vm.createContext(sandbox);
vm.runInContext(scripts[0], sandbox, {timeout:10000});
vm.runInContext(scripts[1].slice(0,stop), sandbox, {timeout:10000});
if (process.argv[4] === 'ornament') {
    sandbox.initial = process.argv[5];
    const shape = vm.runInContext(`({ ...crystal(name,false,false),
        glyph: initial ? alphabet[initial][1] : null })`, sandbox, {timeout:10000});
    process.stdout.write(JSON.stringify(shape));
    return;
}
const result = vm.runInContext('plain(name,"pair",1.6)', sandbox, {timeout:10000});
process.stdout.write(JSON.stringify({id:result.id, key:result.key,
    hole:result.hole, arms:result.arms, stl:Buffer.from(result.buf).toString('base64')}));
