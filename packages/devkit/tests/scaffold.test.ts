import { describe, it, expect, afterEach } from 'vitest';
import { promises as fs } from 'node:fs';
import * as path from 'node:path';
import * as os from 'node:os';
import { scaffoldProject } from '../src/scaffold/scaffold.js';
import { loadTemplate } from '../src/scaffold/template-loader.js';
import { BuildError } from '../src/errors.js';

let tmpDirs: string[] = [];

async function createTmpDir(): Promise<string> {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'xrmforge-scaffold-'));
  tmpDirs.push(dir);
  return dir;
}

afterEach(async () => {
  for (const dir of tmpDirs) {
    await fs.rm(dir, { recursive: true, force: true });
  }
  tmpDirs = [];
});

describe('scaffoldProject', () => {
  it('should create all expected files', async () => {
    const dir = await createTmpDir();

    const result = await scaffoldProject({
      targetDir: dir,
      projectName: 'my-d365-project',
      prefix: 'contoso',
      namespace: 'Contoso',
    });

    expect(result.filesCreated).toContain('package.json');
    expect(result.filesCreated).toContain('tsconfig.json');
    expect(result.filesCreated).toContain('tsconfig.tests.json');
    expect(result.filesCreated).toContain('xrmforge.config.json');
    expect(result.filesCreated).toContain('vitest.config.ts');
    expect(result.filesCreated).toContain('.gitignore');
    expect(result.filesCreated).toContain('.gitattributes');
    expect(result.filesCreated).toContain('src/forms/example-form.ts');
    expect(result.filesCreated).toContain('generated/.gitkeep');
    expect(result.filesCreated).toContain('tests/forms/example-form.test.ts');
    expect(result.filesCreated).toContain('AGENT.md');
    expect(result.filesCreated).toContain('.github/workflows/ci.yml');
    expect(result.filesCreated).toContain('azure-pipelines.yml');
    expect(result.filesCreated).toContain('scripts/validate-form.mjs');
    expect(result.filesCreated).toContain('eslint.config.js');
    expect(result.filesCreated).toHaveLength(18);
  });

  it('should use project name in package.json', async () => {
    const dir = await createTmpDir();

    await scaffoldProject({
      targetDir: dir,
      projectName: 'mycorp-webresources',
      prefix: 'mycorp',
      namespace: 'Mycorp',
    });

    const pkg = JSON.parse(await fs.readFile(path.join(dir, 'package.json'), 'utf-8'));
    expect(pkg.name).toBe('mycorp-webresources');
  });

  it('should use prefix in xrmforge.config.json outDir', async () => {
    const dir = await createTmpDir();

    await scaffoldProject({
      targetDir: dir,
      projectName: 'test',
      prefix: 'contoso',
      namespace: 'Contoso',
    });

    const config = JSON.parse(await fs.readFile(path.join(dir, 'xrmforge.config.json'), 'utf-8'));
    expect(config.build.outDir).toBe('./dist/contoso_/JS');
  });

  it('should use namespace in example form script', async () => {
    const dir = await createTmpDir();

    await scaffoldProject({
      targetDir: dir,
      projectName: 'test',
      prefix: 'contoso',
      namespace: 'Contoso',
    });

    const form = await fs.readFile(path.join(dir, 'src/forms/example-form.ts'), 'utf-8');
    expect(form).toContain('Contoso.Example.onLoad');
  });

  it('should use namespace in xrmforge.config.json entry', async () => {
    const dir = await createTmpDir();

    await scaffoldProject({
      targetDir: dir,
      projectName: 'test',
      prefix: 'myprefix',
      namespace: 'MyPrefix',
    });

    const config = JSON.parse(await fs.readFile(path.join(dir, 'xrmforge.config.json'), 'utf-8'));
    expect(config.build.entries.example_form.namespace).toBe('MyPrefix.Example');
  });

  it('should use namespace in test file', async () => {
    const dir = await createTmpDir();

    await scaffoldProject({
      targetDir: dir,
      projectName: 'test',
      prefix: 'contoso',
      namespace: 'Contoso',
    });

    const test = await fs.readFile(path.join(dir, 'tests/forms/example-form.test.ts'), 'utf-8');
    expect(test).toContain('Contoso.Example');
  });

  it('should ignore legacy-reference/ in eslint.config.js (F-MK13-01)', async () => {
    const dir = await createTmpDir();

    await scaffoldProject({
      targetDir: dir,
      projectName: 'test',
      prefix: 'contoso',
      namespace: 'Contoso',
    });

    // Migration projects keep the old code under legacy-reference/ as a reference;
    // `pnpm lint` (eslint .) must not flag it, or the lint gate is red on unconverted code.
    const eslintConfig = await fs.readFile(path.join(dir, 'eslint.config.js'), 'utf-8');
    expect(eslintConfig).toContain("'legacy-reference/**'");
  });

  it('should flag untyped (any) retrieveRecord responses in validate-form.mjs (F-CONS-02)', async () => {
    const dir = await createTmpDir();

    await scaffoldProject({
      targetDir: dir,
      projectName: 'test',
      prefix: 'contoso',
      namespace: 'Contoso',
    });

    // F-CONS-02: retrieveRecord<T = any> returns `any` by default, so an uncast response
    // is silently any and no other gate catches it (no-explicit-any, tsc, Check 3p all pass).
    // The gate must ship the multi-line check that flags it (verified live against a real-world project:
    // 9 real Muster-2 finds, 0 false positives on the multi-line inline casts).
    const gate = await fs.readFile(path.join(dir, 'scripts/validate-form.mjs'), 'utf-8');
    expect(gate).toContain('checkUntypedRetrieveRecord');
    expect(gate).toContain('Untyped retrieveRecord response');
    expect(gate).toContain('F-CONS-02');
    // The check must be wired into the gate run, not just defined.
    expect(gate).toMatch(/checkUntypedRetrieveRecord\(\s*\n\s*'Untyped retrieveRecord response/);
  });

  it('should generate valid tsconfig.json with @types/xrm', async () => {
    const dir = await createTmpDir();

    await scaffoldProject({
      targetDir: dir,
      projectName: 'test',
      prefix: 'contoso',
      namespace: 'Contoso',
    });

    const tsconfig = JSON.parse(await fs.readFile(path.join(dir, 'tsconfig.json'), 'utf-8'));
    expect(tsconfig.compilerOptions.types).toContain('xrm');
    expect(tsconfig.compilerOptions.target).toBe('ES2020');
    expect(tsconfig.compilerOptions.strict).toBe(true);
  });

  it('should generate AGENT.md with XrmForge rules', async () => {
    const dir = await createTmpDir();

    await scaffoldProject({
      targetDir: dir,
      projectName: 'test',
      prefix: 'contoso',
      namespace: 'Contoso',
    });

    const agent = await fs.readFile(path.join(dir, 'AGENT.md'), 'utf-8');
    expect(agent).toContain('Fields Enum');
    expect(agent).toContain('OptionSet Enum');
    expect(agent).toContain('createFormMock');
    expect(agent).toContain('Never');
    expect(agent).toContain('xrmforge build');
    expect(agent).toContain('Pattern Recognition');
    expect(agent).toContain('setupXrmMock');
    expect(agent).toContain('@types/xrm Pitfalls');
    expect(agent).toContain('parseLookup');
    expect(agent).toContain('@xrmforge/helpers');
    // Lookup convention (F-LMA7-05): Fields vs NavigationProperties distinction must ship
    expect(agent).toContain('NavigationProperties');
  });

  it('should generate GitHub Actions CI workflow', async () => {
    const dir = await createTmpDir();

    await scaffoldProject({
      targetDir: dir,
      projectName: 'test',
      prefix: 'contoso',
      namespace: 'Contoso',
    });

    const ci = await fs.readFile(path.join(dir, '.github/workflows/ci.yml'), 'utf-8');
    expect(ci).toContain('xrmforge generate');
    expect(ci).toContain('xrmforge build');
    expect(ci).toContain('vitest run');
    expect(ci).toContain('npm run validate');
    expect(ci).toContain('XRMFORGE_CLIENT_ID');
    // Credentials come from the XRMFORGE_* env block, never as a CLI flag (no secret
    // in the runner's process list). See OE-12 Stufe 1.
    expect(ci).not.toContain('--client-secret');
  });

  it('should generate Azure DevOps pipeline', async () => {
    const dir = await createTmpDir();

    await scaffoldProject({
      targetDir: dir,
      projectName: 'test',
      prefix: 'contoso',
      namespace: 'Contoso',
    });

    const pipeline = await fs.readFile(path.join(dir, 'azure-pipelines.yml'), 'utf-8');
    expect(pipeline).toContain('xrmforge generate');
    expect(pipeline).toContain('xrmforge build');
    expect(pipeline).toContain('ubuntu-latest');
    expect(pipeline).toContain('XRMFORGE_TENANT_ID');
    // Credentials come from the XRMFORGE_* env block, never as a CLI flag. OE-12 Stufe 1.
    expect(pipeline).not.toContain('--client-secret');
  });

  it('should throw when directory is not empty', async () => {
    const dir = await createTmpDir();
    await fs.writeFile(path.join(dir, 'existing-file.txt'), 'content');

    await expect(scaffoldProject({
      targetDir: dir,
      projectName: 'test',
      prefix: 'contoso',
      namespace: 'Contoso',
    })).rejects.toThrow(BuildError);
  });

  it('should allow directory with only dotfiles', async () => {
    const dir = await createTmpDir();
    await fs.writeFile(path.join(dir, '.git'), 'gitdir');

    const result = await scaffoldProject({
      targetDir: dir,
      projectName: 'test',
      prefix: 'contoso',
      namespace: 'Contoso',
    });

    expect(result.filesCreated.length).toBeGreaterThan(0);
  });

  it('should create target directory if it does not exist', async () => {
    const dir = path.join(await createTmpDir(), 'nested', 'project');

    const result = await scaffoldProject({
      targetDir: dir,
      projectName: 'test',
      prefix: 'contoso',
      namespace: 'Contoso',
    });

    expect(result.filesCreated.length).toBe(18);
    const exists = await fs.access(path.join(dir, 'package.json')).then(() => true).catch(() => false);
    expect(exists).toBe(true);
  });

  it('should include @xrmforge packages in devDependencies', async () => {
    const dir = await createTmpDir();

    await scaffoldProject({
      targetDir: dir,
      projectName: 'test',
      prefix: 'contoso',
      namespace: 'Contoso',
    });

    const pkg = JSON.parse(await fs.readFile(path.join(dir, 'package.json'), 'utf-8'));
    expect(pkg.devDependencies['@xrmforge/cli']).toBeDefined();
    expect(pkg.devDependencies['@xrmforge/testing']).toBeDefined();
    expect(pkg.devDependencies['@types/xrm']).toBeDefined();
  });

  it('should scaffold error-handler with generic wrapCommand and a grid command variant', async () => {
    const dir = await createTmpDir();

    await scaffoldProject({
      targetDir: dir,
      projectName: 'test',
      prefix: 'contoso',
      namespace: 'Contoso',
    });

    const errorHandler = await fs.readFile(path.join(dir, 'src/shared/error-handler.ts'), 'utf-8');
    // F-MK9-02 (1): extra ribbon command parameters flow through type-safely via a
    // generic wrapCommand instead of the old `...args: never[]`.
    expect(errorHandler).toContain('export function wrapCommand<TArgs extends unknown[] = []>');
    // F-MK9-02 (2): commands registered on a subgrid get a GridControl as PrimaryControl,
    // which has no form ui - a dedicated variant with an app-level error banner.
    expect(errorHandler).toContain('export function wrapGridCommand');
    expect(errorHandler).toContain('Xrm.Controls.GridControl');
    expect(errorHandler).toContain('addAppNotification');
    // Ribbon Enable Rules need a synchronous, fail-closed boolean wrapper (an async rule
    // returns a truthy Promise -> button always shown). No banner (runs on every refresh).
    expect(errorHandler).toContain('export function wrapEnableRule');
  });
});

describe('loadTemplate', () => {
  it('should load a template without variables', async () => {
    const content = await loadTemplate('gitignore');
    expect(content).toContain('node_modules/');
    expect(content).toContain('dist/');
    // `.env` must be ignored: the generate prompt can write secrets there (OE-12 Stufe 2).
    expect(content).toContain('.env');
  });

  it('should substitute variables in templates', async () => {
    const content = await loadTemplate('example-form.ts', { namespace: 'TestNS' });
    expect(content).toContain('TestNS.Example.onLoad');
    expect(content).not.toContain('{{namespace}}');
  });

  it('should return template unchanged when no vars provided', async () => {
    const content = await loadTemplate('AGENT.md');
    expect(content).toContain('XrmForge');
    expect(content).not.toContain('{{');
  });

  it('should throw for non-existent template', async () => {
    await expect(loadTemplate('does-not-exist.txt')).rejects.toThrow();
  });
});
