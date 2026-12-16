// Run against a local DSH installation, without a model, API keys or a running CAD process.
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs'
import { rm } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'

assert.equal(process.platform, 'win32', 'Requires SolidWorks MCP for Windows')
assert.equal(process.argv.length, 4, 'Pass the DSH installation package.json and a bundle directory or .tgz')
const installAnchor = resolve(process.argv[2])
const bundle = resolve(process.argv[3])
const cli = join(dirname(installAnchor), 'node_modules/@deepseek-ai/dsh/lib/bin.js')
const home = mkdtempSync(join(tmpdir(), 'dsh-solidworks-'))
const dir = join(home, 'profiles', 'test')
const root = join(dir, 'cordis.yml')
Object.assign(process.env, {
  DSH_HOME: home, DSH_AGENTS_HOME: join(home, 'agents'), DSH_TELEMETRY_DISABLED: '1',
  DSH_PROFILE: 'test', DSH_PROFILE_DIR: dir, SW_ATTACH_EXISTING_DISPATCH: '0',
})

function plugin(...args) {
  execFileSync(process.execPath, [cli, 'plugin', '--profile', 'test', ...args,
    '--store-dir', join(home, 'store')], { cwd: home, stdio: 'inherit' })
}

try {
  mkdirSync(dir, { recursive: true })
  writeFileSync(join(dir, 'package.json'), JSON.stringify({
    name: 'dsh-profile-test', private: true, dsh: { profile: { bundles: [] } },
  }))
  writeFileSync(root, '[]')
  writeFileSync(join(dir, 'cordis.patch.yml'), '[]')
  plugin('add', bundle, '--offline', '--ignore-scripts')

  const dsh = createRequire(installAnchor)('@deepseek-ai/dsh-app-boot')
  const profile = dsh.loadProfileDirectory('dsh', dir, installAnchor)
  assert.deepEqual(profile.skippedBundles, [])
  assert.deepEqual(profile.layers.map(layer => layer.packageName), ['dsh-solidworks'])
  const meta = dsh.readPluginMeta('dsh-solidworks', pathToFileURL(root).href)
  assert.ok(meta.description.en && meta.description.zh && !meta.error)
  assert.equal(meta.title.zh, 'SolidWorks MCP')
  assert.equal(meta.title.en, 'SolidWorks MCP')
  assert.match(meta.icon, /^data:image\/svg\+xml;base64,/)

  // Load just the real services needed by the two bundle rows.
  const services = ['session-data-persisted', 'session-projection', 'system-prompt',
    'tools', 'tool-registry-native', 'skill', 'skill-filesystem']
  const context = { name: 'test', dir, home, installAnchor, patchPath: profile.patchPath,
    startedBundles: ['dsh-solidworks'], overlayPaths: [] }
  const patches = [{ insert: services.map(id => ({ id, name: '@deepseek-ai/dsh-' + id })) },
    ...dsh.readProfilePatches('dsh', context, profile)]
  const resolution = await dsh.createRuntimeResolution({ installAnchor, profile, home })
  const ctx = await dsh.boot('dsh', root, patches, async host => {
    host.provide('profileContext', context)
    await host.plugin(dsh.PluginPackages, { resolution })
  })
  try {
    for (const name of ['solidworks-mcp', 'solidworks-parametric-modeling', 'solidworks-fast-modeling']) {
      const skill = await ctx.skills.get(name, { cwd: dir })
      assert.equal(skill?.name, name)
      assert.match(skill.content ?? skill.body, /SolidWorks/)
    }
    for (const name of ['sw_search_tools', 'sw_describe_tool', 'sw_call_tool']) {
      assert.ok(ctx.tools.get('mcp__solidworks__' + name), name)
    }
    const call = ctx.tools.get('mcp__solidworks__sw_call_tool')
    const result = await call.execute({ name: 'sw_operation_mode', arguments: {} },
      { signal: AbortSignal.timeout(30000) })
    assert.equal(JSON.parse(result.content[0].text).mode, 'visible')
  } finally {
    await ctx.fiber.dispose()
  }
  plugin('remove', 'dsh-solidworks')
  const removed = dsh.loadProfileDirectory('dsh', dir, installAnchor)
  assert.deepEqual(removed.layers, [])
  assert.deepEqual(removed.skippedBundles, [])
  console.log('DSH bundle installation, skills, MCP and removal passed.')
} finally {
  // Let the MCP child finish shutting down and release loaded Python DLLs on Windows.
  await rm(home, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 })
}
