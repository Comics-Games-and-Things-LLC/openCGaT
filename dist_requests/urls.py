from django.urls import path

from . import views

urlpatterns = [
    path('shop/manage/<slug:partner_slug>/product/<slug:product_slug>/log_dist_request/', views.log_dist_request,
         name='log_dist_request'),
    path('partner/<slug:partner_slug>/intake/dist_requests/', views.dist_request_list, name='dist_request_list'),
    path('partner/<slug:partner_slug>/intake/dist_requests/<int:request_id>/', views.dist_request_detail,
         name='dist_request_detail'),
    path('partner/<slug:partner_slug>/intake/dist_requests/<int:request_id>/edit/', views.dist_request_edit,
         name='dist_request_edit'),
    path('partner/<slug:partner_slug>/intake/dist_requests/<int:request_id>/lines/add/',
         views.dist_request_line_edit, name='add_dist_request_line'),
    path('partner/<slug:partner_slug>/intake/dist_requests/<int:request_id>/lines/<int:line_id>/edit/',
         views.dist_request_line_edit, name='edit_dist_request_line'),
    path('partner/<slug:partner_slug>/intake/dist_requests/<int:request_id>/lines/<int:line_id>/delete/',
         views.dist_request_line_delete, name='delete_dist_request_line'),
    path('partner/<slug:partner_slug>/intake/distributors/<int:distributor_id>/dist_requests/',
         views.dist_request_list, name='distributor_dist_request_list'),

]
