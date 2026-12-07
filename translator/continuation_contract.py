"""Explicit restoration provenance; raw recorder seq is not a Bridge checkpoint seq."""
import os


def resolve_restore(anchor,checkpoint_binding=None,bridge_store=None):
    result=dict(restore_level='L1_context_only',disk_snapshot_available=False,
        source_anchor_id=anchor['anchor_id'],source_snapshot_id=anchor['snapshot_id'],
        historical_disk_reconstructed=False,external_side_effects='unknown_not_restored',
        issues=['no_verified_exact_checkpoint_binding'])
    if checkpoint_binding is None:return result
    if bridge_store is None:raise ValueError('trusted_checkpoint_store_required')
    # checkpoint_binding must be obtained by a trusted provenance adapter, never
    # inferred from equal integers or a nearest/latest checkpoint.
    required=('anchor_id','snapshot_id','scope_id','dataset_id','tree_run_id','replay_generation','snapshot_seq')
    identity=anchor['identity']
    expected=dict(anchor_id=anchor['anchor_id'],snapshot_id=anchor['snapshot_id'],scope_id=anchor['scope_id'],
        dataset_id=identity['dataset_id'],tree_run_id=identity['tree_run_id'],
        replay_generation=identity['replay_generation'],snapshot_seq=anchor['snapshot_seq'])
    if any(checkpoint_binding.get(k)!=expected[k] for k in required):raise ValueError('checkpoint_anchor_binding_mismatch')
    sid=checkpoint_binding.get('parent_task_id');cid=checkpoint_binding.get('checkpoint_id')
    if not isinstance(sid,str) or not isinstance(cid,str):raise ValueError('checkpoint_identity_required')
    from checkpoint_freeze import read_frozen_context,digest
    frozen=read_frozen_context(bridge_store,sid,cid,verify_blobs=True)
    context=frozen.get('context') or {}
    if not frozen.get('standard_continuation_allowed'):
        result['issues']=list(frozen.get('issues',[]));return result
    if checkpoint_binding.get('freeze_sha256')!=digest(context):raise ValueError('checkpoint_freeze_binding_mismatch')
    if context.get('source_task_id')!=sid or context.get('checkpoint_id')!=cid:raise ValueError('checkpoint_source_mismatch')
    result.update(restore_level='L2_workspace_restorable',disk_snapshot_available=True,
        parent_task_id=sid,checkpoint_id=cid,freeze_sha256=digest(context),issues=[],
        limitations=frozen.get('limitations',[]),restore_scope='declared_files_only_not_process_or_external_services',
        restore_verified=False)
    return result


def remap_protected_paths(paths,parent_workspace,branch_workspace):
    parent=os.path.normcase(os.path.realpath(parent_workspace));branch=os.path.normcase(os.path.realpath(branch_workspace))
    mapped=[];external=[]
    for path in paths:
        if not isinstance(path,str) or not os.path.isabs(path):raise ValueError('absolute_protected_path_required')
        canonical=os.path.normcase(os.path.realpath(path))
        try:inside=os.path.commonpath([parent,canonical])==parent
        except ValueError:inside=False
        if inside:mapped.append(os.path.join(branch,os.path.relpath(canonical,parent)))
        else:mapped.append(canonical);external.append(canonical)
    return dict(protected_paths=sorted(set(mapped)),external_protected_paths=sorted(set(external)),
                external_side_effects='unknown_not_restored')
