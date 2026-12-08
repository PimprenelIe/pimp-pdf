project('pimp-pdf',
  version: files('src/pimppdf/VERSION'),
  license: 'AGPL-3.0-or-later',
  meson_version: '>= 1.0.0',
)

app_id = 'io.github.PimprenelIe.PimpPdf'

python = import('python')
py = python.find_installation('python3')
pkgdatadir = get_option('prefix') / get_option('datadir') / meson.project_name()
moduledir = pkgdatadir

install_subdir('src/pimppdf', install_dir: moduledir,
  exclude_directories: ['__pycache__'])

conf = configuration_data()
conf.set('PYTHON', py.full_path())
conf.set('MODULEDIR', moduledir)
configure_file(
  input: 'bin/pimp-pdf.in',
  output: 'pimp-pdf',
  configuration: conf,
  install: true,
  install_dir: get_option('bindir'),
  install_mode: 'rwxr-xr-x',
)

subdir('data')

test('pytest', py, args: ['-m', 'pytest', '-q', meson.project_source_root() / 'tests'])
