"""Versioned API owned by Substance Tools' Painter transfer boundary.

Quad Remesher and UVgami expose their own APIs. This module only owns the
Painter High/Low material-and-collection pairing and its resulting receipt.
"""

from __future__ import annotations

import bpy

from .meshy_pipeline import (
  MeshyPipelineError,
  _resolve_low_export_api,
  adopt_retopology_pair as _adopt_retopology_pair,
  load_pipeline_state,
)


PAINTER_TRANSFER_API_VERSION = 1
PAINTER_TRANSFER_SERVICE_ID = 'substance.painter_transfer'


__all__ = (
  'IntegrationApiContractError',
  'PAINTER_TRANSFER_API_VERSION',
  'PAINTER_TRANSFER_SERVICE_ID',
  'adopt_retopology_pair',
  'get_capabilities',
  'get_painter_transfer_api',
  'inspect_transfer_state',
  'revise_source_maps',
  'configure_original_source_revision',
  'dispatch_painter_request',
  'dispatch_painter_bake',
  'dispatch_painter_export_apply',
  'resume_painter_export_apply',
  'complete_painter_export_apply',
)


class IntegrationApiContractError(RuntimeError):
  """Raised before mutation when a provider-owned dependency is incompatible."""


def _scene(scene):
  resolved = scene or bpy.context.scene
  if resolved is None:
    raise ValueError('A Blender scene is required')
  return resolved


def _receipt(operation, payload, *, status='SUCCESS'):
  return {
    **dict(payload or {}),
    'service_id': PAINTER_TRANSFER_SERVICE_ID,
    'api_version': PAINTER_TRANSFER_API_VERSION,
    'operation': operation,
    'status': status,
  }


def get_painter_transfer_api(version=PAINTER_TRANSFER_API_VERSION):
  """Return the exact supported Painter-transfer service."""
  if version != PAINTER_TRANSFER_API_VERSION:
    raise IntegrationApiContractError(
      f'Painter transfer API {version!r} is incompatible with '
      f'{PAINTER_TRANSFER_API_VERSION}'
    )
  return {
    'service_id': PAINTER_TRANSFER_SERVICE_ID,
    'version': PAINTER_TRANSFER_API_VERSION,
    'adopt_retopology_pair': adopt_retopology_pair,
    'inspect_transfer_state': inspect_transfer_state,
    'get_capabilities': get_capabilities,
    'revise_source_maps': revise_source_maps,
    'queue_existing_painter_project': queue_existing_painter_project,
    'configure_original_source_revision': configure_original_source_revision,
    'dispatch_painter_request': dispatch_painter_request,
    'dispatch_painter_bake': dispatch_painter_bake,
    'dispatch_painter_export_apply': dispatch_painter_export_apply,
    'resume_painter_export_apply': resume_painter_export_apply,
    'complete_painter_export_apply': complete_painter_export_apply,
  }


def get_capabilities():
  """Describe the narrow owner boundary without probing other add-ons."""
  return _receipt(
    'get_capabilities',
    {
      'bake_backends': {
        'AUTO': 'Reuse unchanged embedded CLI maps on UPDATE, otherwise bake in Painter',
        'CLI': 'Run Designer baker and embed the results in the requested SPP',
        'PAINTER': 'Force a fresh native Painter bake',
      },
      'default_bake_backend': 'AUTO',
      'bake_completion': 'Require matching SUCCESS and native_completion_kind=saved. Inspect bake_backend_result.',
      'owns': [
        'Baking/high and Baking/low classification',
        'Painter-safe High/Low names and isolated Low materials',
        'Painter transfer checkpoint state',
      ],
      'delegates': [
        'quad-remesher.workflow',
        'uvgami.unwrap',
        'unreal-handoff.painter-low-export',
      ],
    },
  )


def dispatch_painter_request(*, workstation_phase_id, action='UPDATE', bake_backend='AUTO'):
  """Dispatch the existing native operator; this receipt is not completion."""
  if action not in {'CREATE', 'UPDATE'}:
    raise ValueError('Painter dispatch action must be CREATE or UPDATE')
  if not workstation_phase_id:
    raise ValueError('An admitted Painter work phase is required')
  result = bpy.ops.st.export_baking_to_substance_painter(
      'EXEC_DEFAULT', action=action, workstation_phase_id=workstation_phase_id, bake_backend=bake_backend)
  return _receipt('dispatch_painter_request', {'dispatch_only': True,
      'bake_backend_requested': bake_backend,
      'workstation_phase_id': workstation_phase_id, 'operator_result': sorted(result)},
      status='ERROR' if 'CANCELLED' in result else 'SUCCESS')


def dispatch_painter_bake(*, workstation_phase_id, texture_sets=None, context=None, bake_backend='AUTO'):
  """Use the existing selected/all bake function and native request identity."""
  if not workstation_phase_id:
    raise ValueError('An admitted Painter work phase is required')
  from .operators import send_painter_bake_request
  count = send_painter_bake_request(context or bpy.context, selected=texture_sets,
                                   workstation_phase_id=workstation_phase_id, bake_backend=bake_backend)
  return _receipt('dispatch_painter_bake', {'dispatch_only': True,
      'bake_backend_requested': bake_backend,
      'workstation_phase_id': workstation_phase_id, 'texture_sets_queued': count})


def dispatch_painter_export_apply(*, workstation_phase_id, workstation_apply_phase_id, export_resolution=0):
  """Continue the existing export/apply flow with separately admitted apps."""
  if not workstation_phase_id or not workstation_apply_phase_id:
    raise ValueError('Painter and Blender apply phases are both required')
  result = bpy.ops.st.export_painter_textures_and_apply('EXEC_DEFAULT',
      workstation_phase_id=workstation_phase_id,
      workstation_apply_phase_id=workstation_apply_phase_id,
      export_resolution=export_resolution)
  return _receipt('dispatch_painter_export_apply', {'dispatch_only': True,
      'workstation_phase_id': workstation_phase_id,
      'workstation_apply_phase_id': workstation_apply_phase_id,
      'operator_result': sorted(result)}, status='ERROR' if 'CANCELLED' in result else 'SUCCESS')


def revise_source_maps(*, reason, revision_id, resolution=None, context=None):
  """Publish a corrected source-map baseline while retaining the previous one."""
  from .source_revision import revise_source_maps as revise
  return _receipt('revise_source_maps', revise(context or bpy.context,
      reason=reason, revision_id=revision_id, resolution=resolution))


def queue_existing_painter_project(*, preserve_open_project=False):
  from .existing_project import queue_existing_painter_project as queue
  return _receipt('queue_existing_painter_project', queue(
      preserve_open_project=preserve_open_project))


def configure_original_source_revision(*, revision_id, reason, scene=None):
  """Choose a new immutable original for an explicitly regenerated source."""
  from .original_source_revision import configure_original_source_revision as configure
  return _receipt('configure_original_source_revision', configure(
      _scene(scene), revision_id=revision_id, reason=reason))


def inspect_transfer_state(*, scene=None):
  """Read the current Painter-transfer checkpoint without mutation."""
  state = load_pipeline_state(_scene(scene), allow_legacy=True)
  if not state:
    return _receipt(
      'inspect_transfer_state',
      {'available': False, 'asset_base': None, 'stage': None},
    )
  return _receipt(
    'inspect_transfer_state',
    {
      'available': True,
      'asset_base': state.get('asset_base'),
      'stage': state.get('stage'),
      'legacy_read_only': bool(state.get('_legacy_read_only')),
    },
  )


def _optional_low_export_api_status():
  """Preflight UE Unique without taking ownership of its export work."""
  try:
    status, _ = _resolve_low_export_api()
  except MeshyPipelineError as exc:
    raise IntegrationApiContractError(
      f'Invalid painter_low_export_sync integration: {exc}'
    ) from exc
  return status


def adopt_retopology_pair(
  source,
  result,
  state,
  topology_owner_receipt,
  *,
  scene=None,
  resolution=2048,
  margin_pixels=8,
):
  """Create Painter's canonical High/Low pair from an owner-approved result."""
  optional_api = _optional_low_export_api_status()
  adoption = _adopt_retopology_pair(
    _scene(scene),
    source,
    result,
    state,
    topology_owner_receipt,
    resolution=resolution,
    margin_pixels=margin_pixels,
  )
  export_sync = dict(adoption.get('ue_unique_export_sync') or {})
  if not optional_api['available']:
    export_sync.update(optional_api)
  else:
    observed = export_sync.get('api_version')
    expected = optional_api['expected_api_version']
    if observed != expected:
      export_sync.update({
        'available': True,
        'synced': False,
        'error': (
          f'UE Unique sync receipt version {observed!r} did not match {expected}'
        ),
        **optional_api,
      })
    else:
      export_sync.update(optional_api)
      export_sync.setdefault('synced', 'error' not in export_sync)
  adoption['ue_unique_export_sync'] = export_sync
  return _receipt('adopt_retopology_pair', adoption)


def resume_painter_export_apply(**kwargs):
  from .resume_export_apply import resume_existing_export_apply
  return _receipt('resume_painter_export_apply', resume_existing_export_apply(**kwargs))


def complete_painter_export_apply(**kwargs):
  from .resume_export_apply import complete_existing_export_apply
  return _receipt('complete_painter_export_apply', complete_existing_export_apply(**kwargs))
